"""Real HTTP requests against the local trial (compose.joined-local.yml). Standard library only.

    <trial.json written by trial-seed.py> | python trial-check.py <office_id>      exit code 0 = every line is ok

Every expected answer is worked out from the seed's own rows, never from what the server says about itself.
"""
import json
import re
import secrets
import sys
import urllib.error
import urllib.request
from collections import Counter

BASE = 'http://127.0.0.1:18001/api/v1/'
seed = json.load(sys.stdin)
ROWS = {b['canonical_bld_id']: b for b in seed['buildings']}
ARCHITECTS = {a['canonical_arch_id']: a for a in seed['architects']}
HIDDEN = {i for i, b in ROWS.items() if not b['is_publishable']}
done = failed = 0


def call(what, method, path, body=None, token=None, status=200, expect=lambda d: True, show=lambda d: '',
         headers=()):
    """One request; prints one line; returns the decoded body. A hidden building in any answer is a failure."""
    global done, failed
    req = urllib.request.Request(BASE + path, method=method, headers=dict(headers),
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', f'Bearer {token}')
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            got, raw = res.status, res.read().decode()
    except urllib.error.HTTPError as err:
        got, raw = err.code, err.read().decode()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = raw
    try:
        good = got == status and bool(expect(data)) and not HIDDEN & set(re.findall(r'bld_\d{6}', raw))
        note = show(data) if good else raw[:300]
    except (KeyError, IndexError, TypeError) as err:
        good, note = False, f'{err!r} in {raw[:300]}'
    done += 1
    failed += not good
    print(f'{"ok  " if good else "FAIL"} {got} {method:5} {what:48} {note}')
    return data


def ids(cards):
    return [c['canonical_bld_id'] for c in cards]


def styles(cards):
    return [ROWS[i]['style'] for i in ids(cards)]


def true_to_seed(cards):
    """At least one card, no building twice, and each card shows what the seed wrote for that building."""
    def same(card):
        row, meta = ROWS[card['canonical_bld_id']], card['metadata']
        return (card['name'], card['image_url'], meta['axis_style'], meta['axis_country'], meta['axis_city'],
                meta['axis_year'], meta['axis_typology_primary'], meta['axis_material_visual'], meta['architect_id']
                ) == (row['name'], row['display_cover_url'], row['style'], row['location_country'],
                      row['location_city'], row['project_year'], row['typology_primary'], row['material_visual'],
                      row['architect_canonical_ids'][0])
    return bool(cards) and len(set(ids(cards))) == len(cards) and all(same(c) for c in cards)


def true_count(found, wanted):
    """Each found card's "3 of 4 tags match": the counts and the named tags are what the seed row really has."""
    axis = {'style': 'style', 'material_visual': 'material', 'typology_primary': 'use', 'location_country': 'country'}
    return all((f['hit'], f['total']) == (fits(f['card']['canonical_bld_id'], wanted), len(wanted))
               and sorted(f['matched_keys']) == sorted([axis[column], value] for column, value in wanted.items()
                                                       if fits(f['card']['canonical_bld_id'], {column: value}))
               for f in found)


def fits(bld_id, wanted):
    """How many of the wanted traits the seed row has."""
    row = ROWS[bld_id]
    return sum(value in row[column] if isinstance(row[column], list) else value == row[column]
               for column, value in wanted.items())


def full_matches(wanted, hidden=False):
    """Buildings with every wanted trait, best first: more sources, then the lower id."""
    return sorted((i for i in ROWS if fits(i, wanted) == len(wanted) and (i in HIDDEN) == hidden),
                  key=lambda i: (-ROWS[i]['n_sources'], i))


def search(text, wanted, expect, name=None):
    """One text search. `wanted` = the traits a person reads in the text; the tags must say the same."""
    return call(f'taste/recognize/ {name or text!r}', 'POST', 'taste/recognize/', {'text': text}, tok,
                expect=lambda d: d['source'] == 'dictionary' and {t['value'] for t in d['tags']} == set(wanted.values())
                and true_count(d['cards'], wanted) and expect([c['card'] for c in d['cards']]),
                show=lambda d: f"tags {[t['value'] for t in d['tags']]}; cards "
                               f"{[(c['card']['canonical_bld_id'], c['hit'], c['total']) for c in d['cards']]}")


office = sys.argv[1]
name, password = f't{secrets.token_hex(6)}', secrets.token_urlsafe(16)

print('--- no sign-in: public pages and account creation')
call('meta/roles/', 'GET', 'meta/roles/', show=lambda d: [r['label_en'] for r in d['roles']],
     expect=lambda d: [r['value'] for r in d['roles']] == ['student', 'architect', 'designer', 'enthusiast', 'other'])
call('auth/check-handle/ (free)', 'GET', f'auth/check-handle/?id={name}', expect=lambda d: d['available'] is True)
user = call('auth/register/', 'POST', 'auth/register/', {'id': name, 'password': password, 'consent_accepted': True},
            status=201, expect=lambda d: d['access'] and d['user']['handle'] == name)
uid = user['user']['user_id']
call('auth/check-handle/ (now taken)', 'GET', f'auth/check-handle/?id={name}', expect=lambda d: d['available'] is False)
call('auth/login/', 'POST', 'auth/login/', {'handle': name, 'password': password},
     expect=lambda d: d['access'] and d['user']['user_id'] == uid)
call('auth/login/ (wrong password)', 'POST', 'auth/login/', {'handle': name, 'password': 'x'}, status=400,
     expect=lambda d: 'access' not in d)
call('auth/token/refresh/', 'POST', 'auth/token/refresh/', {'refresh': user['refresh']}, expect=lambda d: d['access'])
guest = call('auth/guest/', 'POST', 'auth/guest/', {'display_name': 'trial', 'consent_accepted': True},
             expect=lambda d: d['access'] and d['user']['is_guest'] and d['user']['user_id'] != uid)
beacon = {'url': 'https://images.example.com/x.jpg', 'outcome': 'success'}
call('telemetry/image-load/', 'POST', 'telemetry/image-load/', beacon, status=201, expect=lambda d: d == {'ok': True})
call('telemetry/image-load/ (unknown outcome)', 'POST', 'telemetry/image-load/', {**beacon, 'outcome': 'x'}, status=400)
call('offices/<id>/ (from Make DB architects)', 'GET', f'offices/{office}/', show=lambda d: d['name'],
     expect=lambda d: any((d['name'], d['description'], d['website_url'])
                          == (a['canonical_name'], a['description'], a['website']) for a in ARCHITECTS.values()))
call('discovery/ without a token is refused', 'GET', 'discovery/', status=401, expect=lambda d: 'cards' not in d)
call('wrong Host header is refused', 'GET', 'meta/roles/', status=400, headers={'Host': 'evil.example'}.items())

print('--- signed in: search and ranking over the example rows')
tok = user['access']
wish = {'style': 'Brutalist', 'material_visual': 'concrete', 'typology_primary': 'Museum', 'location_country': 'Japan'}
found = search('brutalist concrete museum in Japan', wish,
               lambda cards: true_to_seed(cards) and len(cards) == 3 and ids(cards) == full_matches(wish)[:3])
wood = {'style': 'Minimalist', 'material_visual': 'wood'}
search('나무로 된 미니멀한 집', wood, name='(Korean)',
       expect=lambda cards: true_to_seed(cards) and len(cards) == 3 and ids(cards) == full_matches(wood)[:3])
# Every full match is a hidden row, so the best the web may show has three of the four traits.
secret = {**wish, 'style': 'Deconstructivist'}
search('deconstructivist concrete museum in Japan', secret, name='(only hidden rows fit)',
       expect=lambda cards: full_matches(secret, hidden=True) and not full_matches(secret) and true_to_seed(cards)
       and [fits(i, secret) for i in ids(cards)] == [3, 3, 3])
nowhere = {'typology_primary': 'Religious Building', 'location_country': 'Peru'}
search('church in Peru', nowhere, name='(nothing fits)',
       expect=lambda cards: cards == [] and not any(fits(i, nowhere) for i in ROWS))
tags = [t for t in found['tags'] if t['axis'] == 'material']
start = call('taste/cards/ (concrete)', 'POST', 'taste/cards/', {'tags': tags}, tok,
             expect=lambda d: true_to_seed([c['card'] for c in d['cards']])
             and true_count(d['cards'], {'material_visual': 'concrete'})
             and ids(c['card'] for c in d['cards']) == full_matches({'material_visual': 'concrete'})[:3],
             show=lambda d: ids(c['card'] for c in d['cards']))
call('images/batch/ (one hidden id asked for)', 'POST', 'images/batch/',
     {'canonical_bld_ids': ['bld_000001', 'bld_000020']}, tok, show=ids,
     expect=lambda d: 'bld_000020' in HIDDEN and ids(d) == ['bld_000001'] and true_to_seed(d))
call('images/diverse-random/', 'GET', 'images/diverse-random/', token=tok, show=lambda d: f'{len(d)} cards',
     expect=lambda d: len(d) == 10 and true_to_seed(d))
call('discovery/', 'GET', 'discovery/', token=tok, expect=lambda d: true_to_seed(d['cards']),
     show=lambda d: f"{len(d['cards'])} cards")
own = {i for i in ARCHITECTS['arch_000001']['building_ids'] if i not in HIDDEN}
call('architects/arch_000001/', 'GET', 'architects/arch_000001/', token=tok,
     expect=lambda d: d['name'] == ARCHITECTS['arch_000001']['canonical_name'] and d['building_count'] == len(own)
     and d['buildings'] and own.issuperset(ids(d['buildings'])),
     show=lambda d: f"{d['name']}, {d['building_count']} buildings")

start_ids = ids(c['card'] for c in start['cards'])
session = call('analysis/sessions/', 'POST', 'analysis/sessions/',
               {'name': 'Trial board', 'taste_tags': tags, 'start_ids': start_ids}, tok, status=201,
               expect=lambda d: d['name'] == 'Trial board' and d['session_status'] == 'active'
               and true_to_seed([d['next_image']]) and d['next_image']['canonical_bld_id'] == start_ids[0],
               show=lambda d: d['next_image']['canonical_bld_id'])
sid, pid, card = session['session_id'], session['project_id'], session['next_image']
wanted, liked, disliked = ROWS[start_ids[0]]['style'], [], []


def is_end(card):
    return card is None or card['canonical_bld_id'] == '__action_card__'


while not is_end(card) and len(liked + disliked) < 12:   # like one style only, dislike the rest
    this = card['canonical_bld_id']
    action, pile = ('like', liked) if ROWS[this]['style'] == wanted else ('dislike', disliked)
    pile.append(this)
    n = len(liked + disliked)
    card = call(f'  swipe {n}', 'POST', f'analysis/sessions/{sid}/swipes/',
                {'canonical_bld_id': this, 'action': action, 'idempotency_key': f'k{n}'}, tok,
                expect=lambda d: d['accepted'] is True and (len(liked), len(disliked), n) == tuple(
                    d['progress'][k] for k in ('like_count', 'dislike_count', 'swipe_count'))
                and (is_end(d['next_image']) or true_to_seed([d['next_image']])
                     and d['next_image']['canonical_bld_id'] not in liked + disliked),
                show=lambda d: f"{action}; next {(d['next_image'] or {}).get('canonical_bld_id')}")['next_image']
result = call('analysis/sessions/<id>/result/ (pgvector order)', 'GET', f'analysis/sessions/{sid}/result/', token=tok,
              expect=lambda d: sorted(ids(d['liked_images'])) == sorted(liked) and true_to_seed(d['liked_images'])
              and true_to_seed(d['predicted_images']) and not set(ids(d['predicted_images'])) & set(liked + disliked)
              and styles(d['predicted_images'][:5]) == [wanted] * 5,
              show=lambda d: f"{len(liked)} likes, all {wanted}; first 5 of {len(d['predicted_images'])} predicted: "
                             f"{styles(d['predicted_images'][:5])}")

print('--- no sign-in: a board made public by its owner')
call('projects/<id>/ before publishing', 'GET', f'projects/{pid}/', status=403, expect=lambda d: 'liked_ids' not in d)
call('projects/<id>/ (owner publishes)', 'PATCH', f'projects/{pid}/', {'is_temp': False, 'visibility': 'public'}, tok,
     expect=lambda d: (d['project_id'], d['is_temp'], d['visibility']) == (pid, False, 'public'))
call('projects/<id>/', 'GET', f'projects/{pid}/', show=lambda d: f"{len(d['liked_ids'])} liked buildings",
     expect=lambda d: d['name'] == 'Trial board' and d['user']['user_id'] == uid
     and sorted(x['id'] for x in d['liked_ids']) == sorted(liked))
call('projects/<id>/recommendations/', 'GET', f'projects/{pid}/recommendations/',
     expect=lambda d: true_to_seed(d['predicted_like_images'])
     and ids(d['predicted_like_images']) == ids(result['predicted_images']),
     show=lambda d: f"{len(d['predicted_like_images'])} cards, the same as the result")
on_board = Counter(ROWS[i]['architect_canonical_ids'][0] for i in liked)
call('projects/<id>/recommended_architects/', 'GET', f'projects/{pid}/recommended_architects/',
     expect=lambda d: [a['board_building_count'] for a in d] == sorted(on_board.values(), reverse=True)[:3]
     and all(a['board_building_count'] == on_board[a['architect_id']]
             and a['name'] == ARCHITECTS[a['architect_id']]['canonical_name'] and a['buildings']
             and set(ids(a['buildings'])) <= set(ARCHITECTS[a['architect_id']]['building_ids']) - set(liked) for a in d),
     show=lambda d: [a['name'] for a in d])
call('projects/<id>/react/ (another user)', 'POST', f'projects/{pid}/react/', {}, guest['access'], status=201,
     expect=lambda d: d == {'reaction_count': 1, 'reacted': True})
call('projects/<id>/reactors/', 'GET', f'projects/{pid}/reactors/', show=lambda d: [u['handle'] for u in d['results']],
     expect=lambda d: d['total'] == 1 and [u['user_id'] for u in d['results']] == [guest['user']['user_id']])
call('users/<id>/', 'GET', f'users/{uid}/',
     expect=lambda d: d['handle'] == name and [b['project_id'] for b in d['boards']['items']] == [pid])
call('users/<id>/projects/', 'GET', f'users/{uid}/projects/',
     expect=lambda d: d['has_more'] is False and [p['project_id'] for p in d['results']] == [pid])

print(f'\n{done} checks, {failed} failed')
sys.exit(bool(failed))
