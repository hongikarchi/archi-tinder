"""Fill archi_data for the local trial (compose.joined-local.yml), inside the `loader` container.

Every row is made up. The tables and the writes come from Make DB's own code in pipeline/;
this file only invents the input and calls it. Same output on every run.
"""
import json
import math
import random
import subprocess
import sys

from core import vocab
from tools.canonical_v2_neon_loader import _connect
from tools.canonical_v2_tag_stats_build import SCHEMA_SQL as TAG_TABLES_SQL

rng = random.Random(2026)
STYLES = sorted(vocab.STYLE)[:6]
PLACES = [('South Korea', 'Seoul'), ('Japan', 'Tokyo'), ('Denmark', 'Copenhagen'), ('Brazil', 'Sao Paulo')]
MATERIALS = ['concrete', 'wood', 'glass', 'brick', 'steel']
KINDS = [('Housing', 'House'), ('Museum', 'Museum'), ('Office', 'Office'), ('Public', 'Library')]


def unit(vec):
    norm = math.sqrt(sum(v * v for v in vec))
    return [round(v / norm, 8) for v in vec]


# One random direction per style plus noise: buildings of a style are neighbours, as real ones are.
centres = {style: [rng.gauss(0, 1) for _ in range(384)] for style in STYLES}
buildings = []
for i in range(1, 2401):   # the discovery feed samples 2 % of the table's pages; fewer rows can sample none
    # Independent digits of i: every style x kind x place x material exists, five rows each.
    style = STYLES[i % 6]
    program, typology = KINDS[i // 6 % 4]
    country, city = PLACES[i // 24 % 4]
    material = MATERIALS[i % 5]
    arch = i % 12 + 1
    images = [f'https://images.example.com/bld_{i:06d}/{n}.jpg' for n in range(3)]
    buildings.append({
        'canonical_bld_id': f'bld_{i:06d}', 'name': f'Example {typology} {i:04d}',
        'location_country': country, 'location_city': city, 'project_year': 1960 + i % 60,
        'architect_canonical_ids': [f'arch_{arch:06d}'], 'architect_names': [f'Example Studio {arch:02d}'],
        'program': program, 'style': style, 'typology_primary': typology, 'typology_tags': [typology],
        'color_tone': sorted(vocab.COLOR_TONE)[i % 8], 'atmosphere': sorted(vocab.ATMOSPHERE)[i % 12],
        'material_visual': [material], 'architectural_elements': ['Courtyard'] if i % 3 == 0 else ['Stair'],
        'visual_description': f'A made-up {style.lower()} {typology.lower()} in {material}.',
        'covers_by_type': {'exterior': images[0], 'interior': images[1], 'drawing': None, 'aerial': None,
                           'detail': None},
        'all_images': images, 'cover_image_url_default': images[0], 'display_cover_url': images[0],
        'source_refs': {'example': [str(i)]}, 'source_urls': {'example': [f'https://example.com/{i}']},
        'confidence_tier': f'T{i % 3 + 1}', 'n_sources': i % 3 + 1, 'year_kind': 'completed',
        'is_publishable': i % 20 != 0,   # 120 rows the web must never show
        'embedding': unit([c + rng.gauss(0, 0.6) for c in centres[style]]),
    })

architects = []
for a in range(1, 13):
    own = [b for b in buildings if b['architect_canonical_ids'] == [f'arch_{a:06d}']]
    architects.append({
        'canonical_arch_id': f'arch_{a:06d}', 'canonical_name': f'Example Studio {a:02d}',
        'description': 'A made-up studio.', 'primary_country': own[0]['location_country'],
        'primary_city': own[0]['location_city'], 'website': 'https://example.com',
        'building_ids': [b['canonical_bld_id'] for b in own], 'n_buildings': len(own),
        'n_buildings_publishable': sum(b['is_publishable'] for b in own),
        'source_refs': {'example': [str(a)]}, 'n_sources': 1, 'confidence_tier': 'T1',
        'portfolio_embedding': unit([sum(col) for col in zip(*(b['embedding'] for b in own))]),
        'is_recommendable': True,
    })

with open('trial.json', 'w', encoding='utf-8') as f:
    json.dump({'buildings': buildings, 'architects': architects}, f)


def tool(name, *args):
    print(f'== {name} {" ".join(args)}', flush=True)
    subprocess.run([sys.executable, f'tools/{name}.py', *args], check=True)


def sql(text):
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(text)


loader_args = ('--upsert', '--input', '/pipeline/trial.json', '--confirm-db-write')
tool('canonical_v2_neon_loader', *loader_args, '--report', '/tmp/report.json')
tool('canonical_v2_architects_neon_loader', *loader_args)
sql(TAG_TABLES_SQL)
tool('r4_deploy_neon', '--ddl', '--apply', '--confirm-db-write')
with open('docs/vnext/BUILDING_IMAGES_DDL_v1_1.sql', encoding='utf-8') as f:
    sql(f.read())
sql("""INSERT INTO building_images (canonical_bld_id, image_asset_id, url, sort_order, projection_version)
       SELECT canonical_bld_id, canonical_bld_id || '-' || n, url, n - 1, 'trial'
       FROM canonical_v2_buildings, jsonb_array_elements_text(all_images) WITH ORDINALITY AS t(url, n)
       ON CONFLICT DO NOTHING""")
