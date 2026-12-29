"""Check MCP-03 claims against captured tools/list and reviewed backend constraints."""
import json
from pathlib import Path


def check(text, catalog):
    errors = []
    for row in text.splitlines():
        if not row.startswith('| ') or row.startswith(('| Server ', '| ---')):
            continue
        server, name, arg, mode, _ = [x.strip() for x in row.strip('|').split('|')]
        key = 'metadata' if server == 'file_metadata' else server
        tool = catalog.get(key, {}).get('tools', {}).get(name)
        if not tool:
            errors.append(f'{server}.{name} missing')
            continue
        props = tool['input']['properties']
        field = props.get(arg, {})
        # JSON Schema strings alone do not imply glob support.
        glob = ((key == 'vips' and arg == 'input_path') or
                (key == 'gpx' and 'wildcard' in field.get('description', '')) or
                (key in {'ffmpeg', 'pandoc'} and 'glob' in tool['description']))
        if (mode not in {'exact', 'list', 'glob', 'list-glob', 'directory', 'none'}
                or (arg not in props and not (mode == 'none' and arg == '-'))
                or ('glob' in mode and not glob)
                or ('list' in mode) != (field.get('type') == 'array')
                or (key == 'gpx' and 'list' in mode and field.get('maxItems') != 200)):
            errors.append(f'{server}.{name} unsupported {arg} {mode}')
    return errors


if __name__ == '__main__':
    import sys
    guide = Path(__file__).with_name('ROUTING.md').read_text(encoding='utf-8')
    catalog = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    errors = check(guide, catalog)
    if errors:
        sys.exit('\n'.join(errors))
    assert check(guide.replace('inspect_file', 'missing_tool'), catalog)
    assert check(guide.replace('path | exact', 'path | glob'), catalog)
    print('MCP-03 routing and negative controls passed')
