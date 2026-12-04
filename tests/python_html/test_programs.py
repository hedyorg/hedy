# https://werkzeug.palletsprojects.com/en/stable/test/
from bs4 import BeautifulSoup

from .fixtures.given import Given
from .fixtures.flask import Client


def test_programs_page_loads_with_lots_of_programs(client: Client, given: Given):
    """Smoke test of the programs page, if there are enough programs for pagination."""
    # GIVEN
    user = given.logged_in_as_new_student()
    for _ in range(20):
        given.some_saved_program(user['username'])

    # WHEN
    response = client.get('/programs')

    # THEN - it succeeds
    assert response.status_code == 200


def test_list_programs_returns_saved_programs(client: Client, given: Given):
    user = given.logged_in_as_new_teacher()
    given.some_saved_program(user['username'])
    given.some_saved_program(user['username'])
    response = client.get('/programs/list')
    assert len(response.get_json()['programs']) == 2


def test_save_program_invalid_program_id_type_returns_400(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Program',
        'level': 1,
        'program_id': 123,
        'adventure_name': 'default',
    }, check=False)
    assert response.status_code == 400


def test_save_program_invalid_shared_type_returns_400(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Program',
        'level': 1,
        'shared': 'yes',
        'adventure_name': 'default',
    }, check=False)
    assert response.status_code == 400


def test_save_program_invalid_adventure_name_type_returns_400(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Program',
        'level': 1,
        'adventure_name': 1,
    }, check=False)
    assert response.status_code == 400


def test_delete_program_invalid_id_type_returns_400(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/delete/', {'id': 123}, check=False)
    assert response.status_code == 400


def test_duplicate_check_invalid_body_type_returns_400(client: Client):
    response = client.post('/programs/duplicate-check', data='[]', content_type='application/json', check=False)
    assert response.status_code == 400


def test_share_program_missing_program_returns_404(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post('/programs/share/missing-program', check=False)
    assert response.status_code == 404


def test_share_program_not_yours_returns_404(client: Client, given: Given):
    owner = given.a_teacher_account(username='shareowner')
    program = given.some_saved_program(owner['username'])
    given.logged_in_as_new_teacher()
    response = client.post(f"/programs/share/{program['id']}", check=False)
    assert response.status_code == 404


def test_submit_program_requires_login_returns_401(client: Client):
    response = client.post_json('/programs/submit', {'id': 'someid'}, check=False)
    assert response.status_code == 401


def test_submit_program_invalid_id_type_returns_400(client: Client, given: Given):
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/submit', {'id': 123}, check=False)
    assert response.status_code == 400


def test_submit_program_not_yours_returns_400(client: Client, given: Given):
    owner = given.a_teacher_account(username='submitowner')
    program = given.some_saved_program(owner['username'])
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/submit', {'id': program['id']}, check=False)
    assert response.status_code == 400


def test_unsubmit_program_requires_teacher_returns_401(client: Client, given: Given):
    given.logged_in_as_new_student()
    response = client.post_json('/programs/unsubmit', {'id': 'someid'}, check=False)
    assert response.status_code == 401


def test_set_favourite_program_invalid_set_type_returns_400(client: Client, given: Given):
    user = given.logged_in_as_new_teacher()
    program = given.some_saved_program(user['username'])
    response = client.post_json('/programs/set_favourite', {'id': program['id'], 'set': 'yes'}, check=False)
    assert response.status_code == 400


def test_set_favourite_program_not_yours_returns_400(client: Client, given: Given):
    owner = given.a_teacher_account(username='favouriteowner')
    program = given.some_saved_program(owner['username'])
    given.logged_in_as_new_teacher()
    response = client.post_json('/programs/set_favourite', {'id': program['id'], 'set': True}, check=False)
    assert response.status_code == 400


def _adventure_status_icon_classes(html: str, adventure_name: str, level: int = 1) -> set[str]:
    soup = BeautifulSoup(html, 'html.parser')
    item = soup.select_one(f'li[data-tab="{adventure_name}"][data-level="{level}"]')
    assert item is not None, f'Adventure {adventure_name} at level {level} not found in index'
    icon = item.select_one('i[data-status-icon]')
    assert icon is not None
    return set(icon.get('class', []))


def test_unsubmit_sets_unsubmitted_flag_and_resubmit_clears_it(client: Client, given: Given):
    teacher = given.a_teacher_account()
    student = given.a_student_account(teacher_username=teacher['username'])
    given.logged_in_as(student)

    save_resp = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Print Program',
        'level': 1,
        'adventure_name': 'print_command',
    })
    save_data = save_resp.get_json()
    program_id = save_data['id']
    assert save_data['save_info'].get('submitted') is None
    assert save_data['save_info'].get('unsubmitted') is None

    submit_resp = client.post_json('/programs/submit', {'id': program_id})
    submit_data = submit_resp.get_json()
    assert submit_data['save_info']['submitted'] is True
    assert submit_data['save_info']['unsubmitted'] is False

    # Teacher unsubmits the program
    given.logged_in_as(teacher)
    unsubmit_resp = client.post_json('/programs/unsubmit', {'id': program_id})
    unsubmit_data = unsubmit_resp.get_json()
    assert unsubmit_data['save_info']['submitted'] is False
    assert unsubmit_data['save_info']['unsubmitted'] is True

    # Student editing & saving keeps unsubmitted=True until they actually resubmit
    given.logged_in_as(student)
    edit_resp = client.post_json('/programs/', {
        'code': 'print Hello updated',
        'name': 'My Print Program',
        'level': 1,
        'program_id': program_id,
        'adventure_name': 'print_command',
    })
    edit_data = edit_resp.get_json()
    assert edit_data['save_info']['submitted'] is False
    assert edit_data['save_info']['unsubmitted'] is True

    # Student resubmits -> submitted=True and unsubmitted=False
    resubmit_resp = client.post_json('/programs/submit', {'id': program_id})
    resubmit_data = resubmit_resp.get_json()
    assert resubmit_data['save_info']['submitted'] is True
    assert resubmit_data['save_info']['unsubmitted'] is False


def test_adventure_index_icons_for_submission_states(client: Client, given: Given):
    teacher = given.a_teacher_account()
    student = given.a_student_account(teacher_username=teacher['username'])
    adventure = 'print_command'

    # Put student in a class with sorted_adventures (standard class setup)
    cls = given.a_class(teacher['username'])
    given.db.add_student_to_class(cls['id'], student['username'])
    given.db.update_class_customizations({
        'id': cls['id'],
        'levels': [1],
        'opening_dates': {},
        'other_settings': [],
        'level_thresholds': {},
        'sorted_adventures': {'1': [{'name': adventure, 'from_teacher': False}]},
    })

    # 1. Saved (never submitted) -> no status icon
    given.logged_in_as(student)
    save_resp = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Print Program',
        'level': 1,
        'adventure_name': adventure,
    })
    program_id = save_resp.get_json()['id']

    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == set()

    # 2. Submitted -> regular paper plane
    client.post_json('/programs/submit', {'id': program_id})
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-regular', 'fa-paper-plane'}

    # 3. Accepted by teacher (ticked) -> regular check circle
    student_adventure_id = f"{student['username']}-{adventure}-1"
    given.db.store_student_adventure({
        'id': student_adventure_id,
        'ticked': True,
        'program_id': program_id,
    })
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-regular', 'fa-circle-check'}

    # 4. Unsubmitted by teacher -> solid round arrow (ticked is cleared)
    given.logged_in_as(teacher)
    client.post_json('/programs/unsubmit', {'id': program_id})
    given.logged_in_as(student)
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-solid', 'fa-arrow-rotate-right'}

    # 5. Edited before resubmitting -> still solid round arrow
    client.post_json('/programs/', {
        'code': 'print Hello fixed',
        'name': 'My Print Program',
        'level': 1,
        'program_id': program_id,
        'adventure_name': adventure,
    })
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-solid', 'fa-arrow-rotate-right'}

    # 6. Resubmitted -> back to regular paper plane
    client.post_json('/programs/submit', {'id': program_id})
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-regular', 'fa-paper-plane'}


def test_adventure_index_icon_without_sorted_adventures_customization(client: Client, given: Given):
    teacher = given.a_teacher_account()
    student = given.a_student_account(teacher_username=teacher['username'])
    adventure = 'print_command'

    given.logged_in_as(student)
    save_resp = client.post_json('/programs/', {
        'code': 'print Hello',
        'name': 'My Print Program',
        'level': 1,
        'adventure_name': adventure,
    })
    program_id = save_resp.get_json()['id']
    client.post_json('/programs/submit', {'id': program_id})

    given.logged_in_as(teacher)
    client.post_json('/programs/unsubmit', {'id': program_id})

    given.logged_in_as(student)
    classes = _adventure_status_icon_classes(client.get('/hedy/1').get_data(as_text=True), adventure)
    assert classes == {'fa-solid', 'fa-arrow-rotate-right'}
