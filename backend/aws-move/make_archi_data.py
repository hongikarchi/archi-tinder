"""Fill the source's archi_data with made-up rows, at the row counts of production's schema snapshot.

    python3 make_archi_data.py --env rehearsal.env [--scale 0.01]

Tables come from Make DB's own DDL in pipeline/, then take the three differences production has. Same rows on every run.
"""
import argparse
import csv
import io
import json
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np

import common

sys.path.insert(0, '/pipeline')
from core import vocab  # noqa: E402
from tools import canonical_v2_architects_neon_loader, canonical_v2_neon_loader, canonical_v2_tag_stats_build  # noqa: E402
from tools import r4_deploy_neon  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--scale', type=float, default=1.0)
args = common.start(parser)

BUILDINGS, WITH_IMAGES, IMAGES = (round(n * args.scale) for n in (39478, 39248, 699038))
ARCHITECTS, TAGS = (round(n * args.scale) for n in (14216, 15655))
PARTS = 8
STYLE, PROGRAM, ATMOSPHERE, COLOR = (sorted(v) for v in (vocab.STYLE, vocab.PROGRAM, vocab.ATMOSPHERE, vocab.COLOR_TONE))
MATERIAL, ELEMENT, TYPOLOGY = (sorted(v) for v in (vocab.MATERIAL_VISUAL_HINTS, vocab.ARCHITECTURAL_ELEMENT, vocab.TYPOLOGY))
PLACES = [('South Korea', '서울'), ('Japan', 'Tokyo'), ('Denmark', 'København'), ('Brazil', 'São Paulo'), (None, None)]
WORDS = ('빛 마당 콘크리트 나무 지붕 계단 골목 창 벽 정원 light court timber stair façade "quoted" it\'s back\\slash 🏛️ '
         'brise-soleil void edge plinth 漢字 comma, semi; {brace} tab\there line\nbreak').split(' ')
CENTRES = np.random.default_rng(1).normal(size=(len(STYLE), 384))
YEARS = [(1900, 'Pre-1900'), (1945, '1900-1945'), (1980, '1945-1980'), (2000, '1980-2000'), (2015, '2000-2015'),
         (9999, '2015+')]


def text(rng, n):
    """About n characters that compress like prose, not like a repeated word."""
    return ' '.join(rng.choice(WORDS) + (f'{rng.getrandbits(40):x}' if rng.random() < .5 else '') for _ in range(n // 10))


def vector(rng, centre, noise=.6):
    v = centre + rng.normal(size=384) * noise
    return '[' + ','.join('%.8g' % x for x in v / np.linalg.norm(v)) + ']'


def array(items):
    return '{' + ','.join('"' + i.replace('\\', '\\\\').replace('"', '\\"') + '"' for i in items) + '}'


def js(value):
    return json.dumps(value, ensure_ascii=False)


def copy(table, rows):
    """rows: dicts with the same keys. None becomes NULL, '' stays an empty string."""
    buf, rows = io.StringIO(), iter(rows)
    first = next(rows)
    out = csv.writer(buf, quoting=csv.QUOTE_ALL)
    null = '\\N'
    for row in (r for part in ([first], rows) for r in part):
        out.writerow(null if v is None else v for v in row.values())
    buf.seek(0)
    with common.connect('SOURCE', 'archi_data', 'ADMIN') as conn, conn.cursor() as cur:
        cur.copy_expert(f"COPY {table} ({','.join(first)}) FROM STDIN (FORMAT csv, NULL '{null}', FORCE_NULL ({','.join(first)}))",
                        buf)


def image_urls(i):
    """17 or 18 a building on average, some 5 more and some 5 fewer; the total is exactly IMAGES."""
    base, extra = divmod(IMAGES, WITH_IMAGES)
    if i > WITH_IMAGES:
        return []
    paired = i <= WITH_IMAGES // 2 * 2
    n = base + (i <= extra) + ((5 if i % 2 else -5) if paired else 0)
    rng = random.Random(i)
    return [f'https://images.example.com/projects/{i:06d}/{rng.getrandbits(256):064x}/사진%20{k:02d}.jpg?width=1680&quality=60'
            for k in range(n)]


def building(i):
    rng, nrng = random.Random(i), np.random.default_rng(i)
    s = i % len(STYLE)
    country, city = rng.choice(PLACES)
    year = rng.choice([None, rng.randint(1850, 2026)])
    urls = image_urls(i)
    typology, material = rng.choice(TYPOLOGY), rng.choice(MATERIAL)
    slots = dict(zip(('exterior', 'interior', 'drawing', 'aerial', 'detail'), urls + [None] * 5))
    return {
        'canonical_bld_id': f'bld_{i:06d}', 'name': f'예시 건물 {i:05d} "Example" {typology}',
        'names_alts': array([f'Alt, {i}', 'back\\slash', ''] if i % 7 == 0 else []),
        'location_city': city, 'location_country': country, 'project_year': year,
        'architect_canonical_ids': array([f'arch_{i % ARCHITECTS + 1:06d}']),
        'architect_names': array([f'Example Studio {i % ARCHITECTS + 1:05d}']),
        'architects_text': None if i % 3 else '', 'program': rng.choice(PROGRAM), 'style': STYLE[s],
        'color_tone': rng.choice(COLOR), 'atmosphere': rng.choice(ATMOSPHERE), 'material_visual': array([material]),
        'visual_description': f'A made-up {STYLE[s]} {typology} in {material}. ' + text(rng, 1500),
        'image_derived': js({'notes': text(rng, 17500), 'score': rng.random(), 'none': None, 'ok': True}),
        'covers_by_type': js(slots), 'all_images': js(urls),
        'best_image_per_cluster': js({str(k): u for k, u in enumerate(urls[:6])}),
        'source_refs': js({'example': [str(i)]}), 'source_urls': js({'example': [f'https://example.com/{i}']}),
        'identity_source': None, 'confidence_tier': f'T{i % 3 + 1}', 'n_sources': i % 3 + 1,
        'cover_image_url_default': urls[0] if urls else None, 'cover_blurhash': None,
        'display_cover_url': urls[0] if urls else None,
        'is_publishable': i % 14 != 0,   # 93 %, as in production
        'publishability_reasons': array([] if i % 14 else ['made-up reason']),
        'typology_primary': typology, 'typology_tags': array([typology]),
        'architectural_elements': array(rng.sample(ELEMENT, 2)), 'source_categories': js({'example': ['집']}),
        'year_kind': 'completed' if year else 'unknown',
        'era': next(label for limit, label in YEARS if year < limit) if year else None,
        'scale': rng.choice([None, *sorted(vocab.SCALE)]),
        'embedding': vector(nrng, CENTRES[s]),
        'created_at': f'2026-0{i % 9 + 1}-15 08:30:00.{i % 1000000:06d}+09', 'updated_at': '2026-05-23 23:59:59.999999-03',
    }


def architect(a):
    rng, nrng = random.Random(-a), np.random.default_rng(10**6 + a)
    own = [f'bld_{i:06d}' for i in range(a - 1 or ARCHITECTS, BUILDINGS + 1, ARCHITECTS)]
    country, city = rng.choice(PLACES)
    return {
        'canonical_arch_id': f'arch_{a:06d}', 'canonical_name': f'Example Studio {a:05d}',
        'name_alts': array([f'예시 건축 {a}']), 'description': None if a % 5 == 0 else text(rng, 1800),
        'primary_country': country, 'primary_city': city, 'office_locations': js([{'city': city}]),
        'website': 'https://example.com', 'building_ids': array(own), 'n_buildings': len(own),
        'n_buildings_publishable': sum(int(b[4:]) % 14 != 0 for b in own), 'countries': array([country] if country else []),
        'top_styles': array(rng.sample(STYLE, 2)), 'top_programs': array(rng.sample(PROGRAM, 2)),
        'feature_distribution': js({s: rng.random() for s in STYLE}), 'source_refs': js({'example': [str(a)]}),
        'n_sources': 1, 'confidence_tier': f'T{a % 3 + 1}', 'hero_building_id': own[0] if own else None,
        'portfolio_embedding': vector(nrng, CENTRES[a % len(STYLE)], 1.0), 'is_recommendable': a % 4 != 0,
    }


def image_rows(part):
    for i in range(1 + part, WITH_IMAGES + 1, PARTS):
        for k, url in enumerate(image_urls(i)):
            yield {'canonical_bld_id': f'bld_{i:06d}', 'image_asset_id': url.split('/')[5], 'url': url, 'sort_order': k,
                   'projection_version': 'made-up-v1'}


def tag_rows(kind):
    axes = ['program', 'style', 'color_tone', 'atmosphere', 'material_visual', 'architectural_elements']
    for t in range(TAGS):
        rng, key = random.Random(t), {'axis': axes[t % 6], 'tag': f'태그 {t:05d}'}
        yield key | {
            'stats': {'doc_freq': t % 900 + 1, 'total_n': 36673, 'idf': rng.random() * 10, 'corpus_version': 'made-up'},
            'centroids': {'n_buildings': t % 900 + 1, 'corpus_version': 'made-up',
                          'centroid': vector(np.random.default_rng(2 * 10**6 + t), CENTRES[t % len(STYLE)]) if kind == 'centroids' else ''},
            'vocabulary': {'display_ko': None if t % 2 else '표시', 'display_en': '', 'is_generic': t % 50 == 0},
        }[kind]


def load(job):
    what, part = job
    if what == 'buildings':
        copy('canonical_v2_buildings', (building(i) for i in range(1 + part, BUILDINGS + 1, PARTS)))
    elif what == 'architects':
        copy('canonical_v2_architects', (architect(a) for a in range(1 + part, ARCHITECTS + 1, PARTS)))
    elif what == 'images':
        copy('building_images', image_rows(part))
    else:
        copy(f'canonical_v2_tag_{what}', tag_rows(what))


def main():
    conn = common.connect('SOURCE', 'archi_data', 'ADMIN')
    conn.autocommit = False
    with conn, conn.cursor() as cur:
        cur.execute(canonical_v2_neon_loader.SCHEMA_SQL)
        cur.execute(canonical_v2_architects_neon_loader.SCHEMA_SQL)
        cur.execute(canonical_v2_tag_stats_build.SCHEMA_SQL)
        r4_deploy_neon.ddl_execute(cur)
        with open('/pipeline/docs/vnext/BUILDING_IMAGES_DDL_v1_1.sql', encoding='utf-8') as f:
            cur.execute(f.read())
        # Production differs from the files in these three points (joined-rehearsal.md, "Schema differences").
        cur.execute("""ALTER TABLE canonical_v2_buildings
            ALTER covers_by_type DROP DEFAULT, ALTER material_visual DROP DEFAULT,
            DROP CONSTRAINT IF EXISTS canonical_v2_buildings_n_sources_check""")
        # Faster: load first, index afterwards.
        cur.execute("""SELECT indexrelid::regclass::text, pg_get_indexdef(indexrelid) FROM pg_index
            WHERE indrelid IN (SELECT oid FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r')
              AND NOT EXISTS (SELECT FROM pg_constraint c WHERE c.conindid = indexrelid)""")
        indexes = cur.fetchall()
        for name, _ in indexes:
            cur.execute(f'DROP INDEX {name}')
        cur.execute('ALTER TABLE building_images DROP CONSTRAINT building_images_canonical_bld_id_fkey')
    jobs = [(w, p) for w in ('buildings', 'architects', 'images') for p in range(PARTS)]
    with common.phase('generate archi_data'), ProcessPoolExecutor(12) as pool:
        list(pool.map(load, jobs + [('stats', 0), ('centroids', 0), ('vocabulary', 0)]))

    def build(statement):
        options = '-c maintenance_work_mem=400MB -c max_parallel_maintenance_workers=4'
        common.rows(common.connect('SOURCE', 'archi_data', 'ADMIN', options), statement)
    with common.phase('index archi_data on the source'), ThreadPoolExecutor(4) as pool:
        list(pool.map(build, [d for _, d in indexes] + [
            'ALTER TABLE building_images ADD FOREIGN KEY (canonical_bld_id) '
            'REFERENCES canonical_v2_buildings(canonical_bld_id) ON DELETE CASCADE']))
    build('VACUUM ANALYZE canonical_v2_buildings')
    build('ANALYZE')


if __name__ == '__main__':
    os.nice(5)
    main()
