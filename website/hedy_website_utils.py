from flask import g

import hedy
from website_content import KEYWORDS_ADVENTURES, adventures_order_per_level
from website.auth import current_user
from website.flask_hedy import g_db


def fetch_student_adventures_cached(ids):
    """Fetch student_adventure rows by ID, reusing any already loaded on flask.g."""
    if not ids:
        return {}
    cache = getattr(g, '_student_adventures_cache', None)
    if cache is None:
        cache = {}
        g._student_adventures_cache = cache
    missing = [sid for sid in ids if sid not in cache]
    if missing:
        fetched = g_db().student_adventures_by_ids(missing)
        for sid in missing:
            cache[sid] = fetched.get(sid)
    return {sid: cache[sid] for sid in ids if cache.get(sid) is not None}


def load_all_adventures_for_index(customizations, user_programs, all_languages_adventures):
    """
    Loads all the default adventures in a dictionary that will be used to populate
    the index, therefore we only need the titles and short names of the adventures.
    """

    keyword_lang = g.keyword_lang
    adventures = all_languages_adventures[g.lang].get_adventures(keyword_lang)
    all_adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
    for short_name, adventure in adventures.items():
        for level in adventure['levels']:
            all_adventures[int(level)].append({
                'short_name': short_name,
                'name': adventure['name'],
                'is_teacher_adventure': False,
                'is_command_adventure': short_name in KEYWORDS_ADVENTURES
            })
    for level, adventures in all_adventures.items():
        adventures_order = adventures_order_per_level().get(level, [])
        index_map = {v: i for i, v in enumerate(adventures_order)}
        adventures.sort(key=lambda pair: index_map.get(
            pair['short_name'],
            len(adventures_order)))

    sorted_adventures = customizations.get('sorted_adventures')
    if sorted_adventures:
        # We make sure to only get valid levels
        sorted_adventures = {k: v for k, v in sorted_adventures.items() if int(k) <= hedy.HEDY_MAX_LEVEL}

        builtin_map = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        adventure_ids = []
        for level, order_for_level in sorted_adventures.items():
            if int(level) > hedy.HEDY_MAX_LEVEL:
                continue
            for a in order_for_level:
                if a['from_teacher']:
                    adventure_ids.append(a['name'])
            builtin_map[int(level)] = {a['short_name']: a for a in all_adventures[int(level)]}

        teacher_adventure_map = g_db().batch_get_adventures(adventure_ids)
        all_adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        for level, order_for_level in sorted_adventures.items():
            for adventure in order_for_level:
                if adventure['from_teacher'] and (db_row := teacher_adventure_map.get(adventure['name'])):
                    all_adventures[int(level)].append({
                        'short_name': db_row['id'],
                        'name': db_row['name'],
                        'is_teacher_adventure': True,
                        'is_command_adventure': False
                    })
                if not adventure['from_teacher'] and (adv := builtin_map[int(level)].get(adventure['name'])):
                    all_adventures[int(level)].append(adv)

    if user_programs and any(user_programs.values()) and (username := current_user().get('username')):
        matched = []
        for level, adventures in all_adventures.items():
            level_programs = user_programs.get(level, {})
            if not level_programs:
                continue
            for adventure in adventures:
                name = adventure['short_name']
                if name not in level_programs:
                    continue
                student_adventure_id = f"{username}-{name}-{level}"
                matched.append((adventure, level_programs[name], student_adventure_id))

        student_adventures = fetch_student_adventures_cached(
            [sid for _, _, sid in matched]
        )
        for adventure, program, student_adventure_id in matched:
            student_adventure = student_adventures.get(student_adventure_id)
            if student_adventure and student_adventure['ticked']:
                adventure['state'] = 'ticked'
            elif program.submitted:
                adventure['state'] = 'submitted'
            elif program.unsubmitted:
                adventure['state'] = 'unsubmitted'

    return all_adventures


def unique_adventures_list(adventures_by_level):
    """
    Given a dict {level: [adventure_dict, ...]}, return a list of unique dicts
    with keys 'short_name' and 'name' for each unique short_name.
    """
    seen = set()
    result = []
    for level_adventures in adventures_by_level.values():
        for adv in level_adventures:
            sn = adv['short_name']
            if sn not in seen:
                seen.add(sn)
                result.append({'short_name': sn, 'name': adv['name']})
    result.sort(key=lambda x: x['name'].lower())
    return result
