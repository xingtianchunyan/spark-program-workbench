"""Read-only offline preflight of an installed workbench with an unpacked panel or ZIP."""
import argparse
import json
import re
import sys
import zipfile
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.assets = Counter(), []
        self.labels = {}
        self.button = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        key = attrs.get('id')
        if key:
            self.ids[key] += 1
        if tag == 'button':
            self.button = key
        if tag in ('script', 'link'):
            asset = attrs.get('src') or attrs.get('href') or ''
            if asset.startswith('/static/'):
                self.assets.append(asset.split('?',1)[0].removeprefix('/static/'))

    def handle_data(self, text):
        if self.button:
            self.labels[self.button] = self.labels.get(self.button, '') + text

    def handle_endtag(self, tag):
        if tag == 'button':
            self.button = None


def check(root, panel):
    errors = []
    def read(path):
        return (root / path).read_text(encoding='utf-8-sig')
    def version(text, key):
        match = re.search(r'\b'+key+r'\s*=\s*"(\d+\.\d+\.\d+)"', text)
        if not match:
            errors.append('未识别版本 '+key)
        return match[1] if match else '?'
    main = version(read('spark_web/config.py'), 'BUILD_VERSION')
    client = version(read('spark_web/static/app.js'), 'CLIENT_BUILD')
    if main != client:
        errors.append('网页与服务端版本不一致')
    if panel.is_dir():
        meta, guide = [(panel / name).read_text(encoding='utf-8-sig') for name in ('manifest.json','README.md')]
    else:
        with zipfile.ZipFile(panel) as z:
            if z.testzip() or len(set(z.namelist())) != len(z.namelist()):
                errors.append('扩展 ZIP 损坏或有重复文件')
            meta, guide = [z.read(name).decode('utf-8-sig') for name in ('manifest.json','README.md')]
    ext = json.loads(meta)['version']
    if not guide.splitlines()[0].endswith(' '+ext):
        errors.append('扩展自述与 manifest 版本不一致')
    for name in ('PACKAGE_CONTENTS.md','README_BROWSER.md','UPGRADE_BROWSER_V2.md'):
        header = '\n'.join(read(name).splitlines()[:4])
        if not all('v'+v in header for v in (main,ext)):
            errors.append(name+' 缺少当前版本组合')
    shell = Shell()
    html = read('spark_web/static/index.html')
    shell.feed(html)
    for key,n in shell.ids.items():
        if n != 1:
            errors.append('重复控件 '+key)
    for asset in shell.assets:
        if not (root/'spark_web/static'/asset).is_file():
            errors.append('缺少资源 '+asset)
    for key,label in {'refresh':'扫描新提案和更新','inspectNotion':'只读检查',
                      'confirmNotionJob':'仅确认此项并回读验证','translateDraft':'中英互译',
                      'parseAi':'AI 智能解析','parseRegex':'正则解析'}.items():
        if shell.labels.get(key,'').strip() != label:
            errors.append('请核对按钮 '+key+' 与操作说明')
    if '刷新并自动同步' in html or 'SPARK_NOTION_AUTO_EXECUTE=1' in read('.env.example'):
        errors.append('旧版自动写入说明仍然存在')
    return main, ext, errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--panel',type=Path,required=True)
    args = parser.parse_args()
    try:
        main, ext, errors = check(args.root,args.panel)
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        sys.exit('检查失败 · '+str(exc))
    if errors:
        sys.exit('\n'.join(errors))
    print('检查通过 · 工作台 v'+main+' · 评审侧栏 v'+ext)
