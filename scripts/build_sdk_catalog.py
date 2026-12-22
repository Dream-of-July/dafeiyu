"""Build a private catalog from a local 2.2.1 SDK tarball. No downloads or extraction to disk."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luo import _sdk_file as sdk, onebot_catalog as public


def title(action):
    # The archive has no per-action descriptions. Keep compatibility warnings
    # used by the workbench and protocol authorizers, even for standard names.
    label = public.ACTIONS[action][0] if action in public.ACTIONS else action.strip('._').replace('_', ' ')
    if action == '_get_model_show':
        return label + '（仅兼容 mock）'
    if action in {'.get_word_slices', '_set_model_show', 'create_collection',
                  'get_recent_contact', 'nc_get_packet_status', 'set_group_anonymous', 'set_group_anonymous_ban'}:
        return label + '（此版本未实现）'
    if action == 'set_restart':
        return label + '（此版本不支持）'
    return label


def build(archive):
    with archive.open('rb') as stream:
        raw = stream.read(1024 * 1024)
    if hashlib.sha512(raw).hexdigest() != sdk.ARCHIVE_SHA512:
        raise ValueError('SDK 压缩包摘要不匹配，需要 2.2.1 原包')
    # Only parse the verified bytes. Never import or run code from the package.
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as pack:
        def decl(name):
            body = pack.extractfile('package/dist/types/' + name + '.d.ts').read().decode()
            return re.sub(r'/\*.*?\*/', '', body, flags=re.S)

        package = json.load(pack.extractfile('package/package.json'))
        actions, params, results = map(decl, ('actions', 'params', 'results'))

    structs = {}
    for text in (params, results):
        for name, bases, body in re.findall(r'export (?:interface|type) (\w+)\s*([^\n{]*)\{(.*?)\n\}', text, re.S):
            fields = re.findall(r'^    (\w+\??): ([^;\n]*);', body, re.M)
            structs[name] = (re.findall(r'\b\w+\b', bases), dict(fields))

    def resolve(name, depth=0):
        if depth > 6:
            return {}
        parents, fields = structs.get(name, ([], {}))
        out = {}
        for parent in parents:
            out.update(resolve(parent, depth + 1))
        out.update(fields)
        return out

    simple = set(re.findall(r'^export interface (\w+)(?: extends \w+)? \{', params, re.M))
    entries = re.findall(r"^    '?([\w.]+)'?: \{\s*params: (\w+);\s*data: ([^;]+);", actions, re.M)
    catalog, shapes, items, opaque = {}, {}, {}, []
    for name, param, result in sorted(entries):
        inputs = resolve(param)
        summary = param
        if param == 'JsonObject':
            opaque.append(name)
            summary = '无必填参数'
        elif param in simple:
            summary = ' · '.join(k + ':' + (v if len(v) <= 60 else '复合类型') for k, v in inputs.items())
        outputs = resolve(result)
        if result.endswith('[]') or result == 'JsonArray':
            outputs = {'root': 'Array'}
            if result.endswith('[]') and (record := resolve(result[:-2])):
                items[name] = record
        elif not outputs and name in public.SHAPES:
            outputs = public.SHAPES[name][1]
            if name == 'get_msg':
                # Preserve the old index's subset (only unpadded Markdown columns).
                outputs = {k: v for k, v in outputs.items() if k in ('message_type', 'message_id', 'real_id')}
        catalog[name] = (title(name), summary, result)
        shapes[name] = (inputs, outputs)
    version = package['version']
    source = f"https://registry.npmjs.org/{package['name']}/-/sdk-{version}.tgz"
    return dict(snow_catalog=dict(VERSION=version, SOURCE=source, SHA512=sdk.ARCHIVE_SHA512, ACTIONS=catalog),
                sdk_shapes=dict(SOURCE=public.SOURCE, SPEC_DIGEST=public.SPEC_DIGEST, OPEN_PARAMS=opaque,
                                ITEMS=items, SHAPES=shapes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        data = build(args.archive)
        raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
        sdk.decode(raw)
        # Rerunning on a migrated machine must not change the titles included
        # in fingerprints of previously approved drivers and protocols.
        try:
            existing, _ = sdk.load()
        except RuntimeError:
            existing = None  # allow replacement of an invalid catalog
        if existing and existing['SHA512'] == sdk.ARCHIVE_SHA512:
            print('本机已有通过校验的完整目录，已保留。')
            return
        with tempfile.TemporaryDirectory(dir=sdk.LOCAL.parent) as folder:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
                tmp.write(raw)
            os.replace(tmp.name, sdk.LOCAL)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(f"已生成 {sdk.LOCAL}，共 {len(data['snow_catalog']['ACTIONS'])} 个动作。请仅供本机使用。")


if __name__ == '__main__':
    main()
