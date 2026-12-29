"""Read-only offline preflight of an installed workbench with an unpacked panel or ZIP."""
import argparse
import hashlib
import json
import re
import stat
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


def _source_guide(archive, source):
    """Check the packaged files against one clean, independently trusted source tree."""
    if not source.is_dir() or source.is_symlink():
        raise ValueError('--panel-source 需要独立的扩展源码目录')
    originals = {}
    for path in source.rglob('*'):
        if path.is_symlink():
            raise ValueError('扩展源码目录含符号链接')
        if path.is_file():
            originals[path.relative_to(source).as_posix()] = path
    if not {'manifest.json', 'README.md'} <= originals.keys():
        raise ValueError('源码中缺少 manifest.json 或 README.md')
    names = {item.filename for item in archive.infolist() if not item.is_dir()}
    missing = originals.keys() - names - {'README.md', 'PRIVACY.md'}
    if missing or names - originals.keys():
        raise ValueError('扩展 ZIP 与源码的文件清单不一致')
    for item in archive.infolist():
        if stat.S_ISLNK(item.external_attr >> 16):
            raise ValueError('扩展 ZIP 含符号链接')
        if item.is_dir():
            if not any(name.startswith(item.filename) for name in names):
                raise ValueError('扩展 ZIP 含额外目录')
            continue
        path = originals[item.filename]
        if path.stat().st_size != item.file_size:
            raise ValueError('扩展文件大小不一致 '+item.filename)
        with path.open('rb') as original, archive.open(item) as packed:
            if hashlib.file_digest(original, 'sha256').digest() != hashlib.file_digest(packed, 'sha256').digest():
                raise ValueError('扩展文件内容不一致 '+item.filename)
    return originals['README.md'].read_text(encoding='utf-8-sig')


def check(root, panel, panel_source=None):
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
        if panel_source is not None:
            raise ValueError('--panel-source 只能与 ZIP 配合使用')
        meta, guide = [(panel / name).read_text(encoding='utf-8-sig') for name in ('manifest.json','README.md')]
    else:
        with zipfile.ZipFile(panel) as z:
            if len(set(z.namelist())) != len(z.namelist()):
                raise ValueError('扩展 ZIP 有重复文件')
            if panel_source is not None:
                guide = _source_guide(z, panel_source)
            else:
                if z.testzip():
                    raise ValueError('扩展 ZIP 损坏')
                if 'README.md' not in z.namelist():
                    raise ValueError('扩展 ZIP 未包含 README.md，请用 --panel-source 指定对应版本的可信源码目录')
                guide = z.read('README.md').decode('utf-8-sig')
            meta = z.read('manifest.json').decode('utf-8-sig')
    ext = json.loads(meta)['version']
    if not guide or not guide.splitlines()[0].endswith(' '+ext):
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
    parser.add_argument('--panel-source', type=Path, help='检查商店 ZIP 时，指定同一版本的可信扩展源码目录')
    args = parser.parse_args()
    try:
        main, ext, errors = check(args.root, args.panel, args.panel_source)
    except (KeyError, ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        sys.exit('检查失败 · '+str(exc))
    if errors:
        sys.exit('\n'.join(errors))
    print('检查通过 · 工作台 v'+main+' · 评审侧栏 v'+ext)
