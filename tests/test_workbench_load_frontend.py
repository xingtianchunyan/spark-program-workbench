from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class WorkbenchInitialLoadTests(unittest.TestCase):
    def test_transient_failure_retries_and_persistent_failure_stops(self):
        node = shutil.which("node") or shutil.which("node.cmd")
        if node is None:
            self.skipTest("Node.js is required for the frontend load test")
        app_js = Path(__file__).resolve().parents[1] / "spark_web" / "static" / "app.js"
        script = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[2], 'utf8');
const start = source.indexOf('async function loadInitialWorkbench(');
const end = source.indexOf('\nloadInitialWorkbench()', start);
if (start < 0 || end < 0) {
  console.error('首次工作台加载缺少自动重试函数');
  process.exit(1);
}
eval(source.slice(start, end));
(async () => {
  let attempts = 0;
  const delays = [], statuses = [];
  await loadInitialWorkbench(async () => {
    attempts++;
    if (attempts < 3) throw new Error('temporary network failure');
  }, async ms => delays.push(ms), text => statuses.push(text));
  if (attempts !== 3) throw new Error(`临时故障后应成功于第 3 次，实际 ${attempts}`);
  if (JSON.stringify(delays) !== '[1000,2000]') throw new Error(`退避间隔错误：${delays}`);
  if (statuses.length !== 2 || !statuses.every(x => x.includes('重试'))) {
    throw new Error(`重试状态提示缺失：${statuses}`);
  }

  attempts = 0;
  let finalError = null;
  try {
    await loadInitialWorkbench(async () => {
      attempts++;
      throw new Error('persistent failure');
    }, async () => {}, text => statuses.push(text));
  } catch (error) { finalError = error; }
  if (!finalError || finalError.message !== 'persistent failure') throw new Error('最终错误未向上传递');
  if (attempts !== 3) throw new Error(`持续故障应停止于第 3 次，实际 ${attempts}`);
  if (!statuses.at(-1).includes('刷新')) throw new Error('持续故障后缺少人工刷新提示');

  attempts = 0;
  try {
    await loadInitialWorkbench(async () => {
      attempts++;
      throw new Error('已取消登录');
    }, async () => { throw new Error('取消登录后不应等待重试'); }, text => statuses.push(text));
  } catch (error) { finalError = error; }
  if (attempts !== 1) throw new Error(`取消登录不应重试，实际调用 ${attempts} 次`);
  console.log('transient retry and bounded failure: OK');
})().catch(error => { console.error(error.stack || error); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as tmp:
            runner = Path(tmp) / "workbench-load-test.js"
            runner.write_text(script, encoding="utf-8")
            result = subprocess.run(
                [node, str(runner), str(app_js)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
