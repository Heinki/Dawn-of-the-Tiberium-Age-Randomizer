"""Package shared generation code under the APWorld's private namespace.

Resolve local imports at build time, including imports inside functions. No game
files, launcher installation, global import aliases, or extraction are needed by
an installed APWorld. The static configuration reader uses zip-safe resources.
"""

import ast
import pprint
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

STATIC_READER = '''"""Read immutable generation configuration from the APWorld archive."""
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
import json
from .schema import validate_sections, StaticConfigError

@lru_cache(maxsize=None)
def _read(relative_path):
    if relative_path.startswith('/') or '..' in relative_path.split('/'):
        raise StaticConfigError('Invalid static config path')
    resource = files(__package__.rsplit('.randomizer', 1)[0]).joinpath('configs', relative_path)
    document = json.loads(resource.read_text(encoding='utf-8-sig'))
    if document.get('schema_version') != 1:
        raise StaticConfigError('Unsupported static config schema')
    sections = document['sections']
    validate_sections(relative_path, sections, str(resource))
    return sections

def load_static_config(relative_path):
    return deepcopy(_read(relative_path))

load_static_config.cache_clear = _read.cache_clear

def static_config_section(relative_path, section, expected_type):
    result = load_static_config(relative_path)[section]
    if not isinstance(result, expected_type):
        raise StaticConfigError('Invalid static config section')
    return result
'''


def frozen_techno_records(techno_records):
    """Restore tuple fields lost when generated records pass through JSON."""
    return tuple(
        {
            **record,
            **{
                key: tuple(record.get(key, ()))
                for key in ('owners', 'playable_owners', 'prerequisites')
            },
        }
        for record in techno_records
    )


def generation_files(techno_records, enhanced_records, classic_campaign):
    """Yield deterministic archive entries for the source dependency closure."""
    techno_records = frozen_techno_records(techno_records)
    enhanced_records = frozen_techno_records(enhanced_records)
    pending = ['randomizer.generation.service', 'Archipelago.run_manifest']
    seen = set()
    output = {
        'dta/_vendor/__init__.py': b'',
        'dta/_vendor/randomizer/dta/_generation_techno.py':
            (
                'RECORDS = ' + pprint.pformat(techno_records, sort_dicts=True) + '\n'
                + 'ENHANCED_RECORDS = ' + pprint.pformat(enhanced_records, sort_dicts=True) + '\n'
                + f'CLASSIC_CAMPAIGN = {classic_campaign!r}\n'
            ).encode('utf-8'),
    }
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        path = ROOT.joinpath(*module.split('.')).with_suffix('.py')
        is_package = not path.is_file()
        if is_package:
            path = ROOT.joinpath(*module.split('.'), '__init__.py')
        if not path.is_file():
            continue  # Imported symbol, not a module.
        parts = module.split('.')
        pending.extend('.'.join(parts[:index]) for index in range(1, len(parts)))
        source = STATIC_READER if module == 'randomizer.config.static' else path.read_text(encoding='utf-8')
        tree = ast.parse(source)
        if module == 'randomizer.dta.rules':
            node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'techno_catalogue')
            node.body = ast.parse(
                'from ._generation_techno import RECORDS, ENHANCED_RECORDS\n'
                'return ENHANCED_RECORDS if enhanced else RECORDS'
            ).body
        if module == 'randomizer.rewards.dta_definitions':
            node = next(
                node for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == 'classic_campaign_available'
            )
            node.body = ast.parse(
                'from randomizer.dta._generation_techno import CLASSIC_CAMPAIGN\n'
                'return CLASSIC_CAMPAIGN'
            ).body

        package = parts if is_package else parts[:-1]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    target_parts = package[:len(package) - node.level + 1]
                    if node.module:
                        target_parts += node.module.split('.')
                    target = '.'.join(target_parts)
                else:
                    target = node.module or ''
                if target.split('.')[0] in {'randomizer', 'Archipelago'}:
                    pending.append(target)
                    pending.extend(target + '.' + alias.name for alias in node.names if alias.name != '*')
                    if not node.level:
                        node.level = len(package) + 1
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split('.')[0] in {'randomizer', 'Archipelago'}:
                        raise ValueError(f'Use from-imports for bundled local module: {module}: {alias.name}')
        relative = path.relative_to(ROOT).as_posix()
        output['dta/_vendor/' + relative] = (ast.unparse(tree) + '\n').encode('utf-8')
    for path in sorted((ROOT / 'configs').rglob('*.json')):
        if 'player' not in path.relative_to(ROOT / 'configs').parts and path.name not in {'.bundle_manifest.json', 'bundle_manifest.json'}:
            output['dta/_vendor/' + path.relative_to(ROOT).as_posix()] = path.read_bytes()
    return sorted(output.items())
