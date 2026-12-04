"""Tests for main app.py routes and functions."""
import io
import json
import uuid
import zipfile
import zlib
from types import SimpleNamespace
import pyembroidery
import pytest
import app as hedy_app
from tests.python_html.fixtures.flask import Client


@pytest.fixture()
def client(app):
    return Client(app.test_client())


def assert_html_response(response):
    assert response.status_code == 200
    assert response.mimetype == 'text/html'
    assert response.get_data(as_text=True).strip() != ''


def last_template_context(template_variables):
    assert template_variables
    return template_variables[-1]


class TestFeatureFlagInitialization:
    """Test compatibility of hedy.external feature flag initialization."""

    def test_initialize_feature_flags_prefers_context_initializer(self, monkeypatch):
        calls = []

        def initialize_from_context(context):
            calls.append(("from_context", context))

        def initialize_legacy(frontend_environment=None, feature_flags=None):
            calls.append(("legacy", frontend_environment, feature_flags))

        monkeypatch.setattr(
            hedy_app.hedy,
            'external',
            SimpleNamespace(
                initialize_frontend_feature_flags_from_context=initialize_from_context,
                initialize_frontend_feature_flags=initialize_legacy,
            ),
        )

        hedy_app.initialize_hedylang_feature_flags_for_request()

        assert len(calls) == 1
        assert calls[0][0] == "from_context"
        assert calls[0][1] == hedy_app.get_frontend_feature_flags_context()

    def test_initialize_feature_flags_uses_legacy_when_context_initializer_missing(self, monkeypatch):
        calls = []

        def initialize_legacy(frontend_environment=None, feature_flags=None):
            calls.append((frontend_environment, feature_flags))

        monkeypatch.setattr(
            hedy_app.hedy,
            'external',
            SimpleNamespace(
                initialize_frontend_feature_flags=initialize_legacy,
            ),
        )

        hedy_app.initialize_hedylang_feature_flags_for_request()

        assert len(calls) == 1
        expected_context = hedy_app.get_frontend_feature_flags_context()
        assert calls[0][0] == expected_context["frontend_environment"]
        assert calls[0][1] == expected_context["feature_flags"]

    def test_initialize_feature_flags_is_noop_when_initializer_missing(self, monkeypatch):
        monkeypatch.setattr(hedy_app.hedy, 'external', SimpleNamespace())

        # Should not raise if neither initializer is available.
        hedy_app.initialize_hedylang_feature_flags_for_request()


class TestMainPageRoute:
    """Test the main landing page route."""

    def test_main_page_loads(self, client, template_variables):
        """Test GET /."""
        response = client.get('/')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'start'
        assert context['page_title'] == 'Hedy - Textual programming made easy'

    def test_main_page_with_locale(self, client, template_variables):
        """Test main page with locale parameter."""
        response = client.get('/?language=nl')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'start'
        assert context['page_title'] == 'Hedy - Een graduele programmeertaal'


class TestHedyEditorRoute:
    """Test the Hedy code editor route."""

    def test_hedy_level_1(self, client, template_variables):
        """Test GET /hedy/1 (level 1 editor)."""
        response = client.get('/hedy/1')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'hedy'
        assert context['level'] == 1

    def test_hedy_level_with_adventure(self, client, template_variables):
        """Test GET /hedy/1 with adventure parameter."""
        response = client.get('/hedy/1?adventure=intro')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'hedy'
        assert context['javascript_page_options']['page'] == 'code'

    def test_hedy_level_high_returns_no_such_level_message(self, client):
        """Test out-of-range level returns a meaningful 404 page."""
        response = client.get('/hedy/25', check=False)
        assert response.status_code == 404
        assert response.mimetype == 'text/html'
        body = response.get_data(as_text=True)
        assert body.strip() != ''
        assert '<html' in body.lower()

    def test_hedy_batches_student_adventures_and_queries_programs_once(
        self, client, given, template_variables, monkeypatch
    ):
        """GET /hedy/<level> fetches user programs once and batches student_adventures reads."""
        teacher = given.a_teacher_account()
        class_ = given.a_class(teacher['username'])
        given.db.update_class_customizations({
            'id': class_['id'],
            'levels': [1, 2],
            'opening_dates': {},
            'other_settings': [],
            'level_thresholds': {},
            'sorted_adventures': {
                '1': [
                    {'name': 'print_command', 'from_teacher': False},
                    {'name': 'parrot', 'from_teacher': False},
                ],
                '2': [
                    {'name': 'ask_command', 'from_teacher': False},
                ],
            },
        })
        student = given.logged_in_as_new_student()
        given.db.add_student_to_class(class_['id'], student['username'])

        p1 = given.some_saved_program(
            student['username'],
            level=1,
            adventure_name='print_command',
            name='Print saved',
            code='print hi',
            submitted=True,
        )
        given.some_saved_program(
            student['username'],
            level=1,
            adventure_name='parrot',
            name='Parrot saved',
            code='print squawk',
            submitted=True,
        )
        p2 = given.some_saved_program(
            student['username'],
            level=2,
            adventure_name='ask_command',
            name='Ask saved',
            code='x is ask hi',
            submitted=True,
        )
        given.db.store_student_adventure({
            'id': f"{student['username']}-print_command-1",
            'ticked': True,
            'program_id': p1['id'],
        })
        given.db.store_student_adventure({
            'id': f"{student['username']}-ask_command-2",
            'ticked': True,
            'program_id': p2['id'],
        })

        counts = {
            'programs_for_user': 0,
            'last_level_programs_for_user': 0,
            'student_adventure_by_id': 0,
            'student_adventures_by_ids': 0,
        }
        orig_programs_for_user = given.db.programs_for_user
        orig_last_level = given.db.last_level_programs_for_user
        orig_sa_single = given.db.student_adventure_by_id
        orig_sa_batch = given.db.student_adventures_by_ids

        def tracked_programs_for_user(*args, **kwargs):
            counts['programs_for_user'] += 1
            return orig_programs_for_user(*args, **kwargs)

        def tracked_last_level(*args, **kwargs):
            counts['last_level_programs_for_user'] += 1
            return orig_last_level(*args, **kwargs)

        def tracked_sa_single(*args, **kwargs):
            counts['student_adventure_by_id'] += 1
            return orig_sa_single(*args, **kwargs)

        def tracked_sa_batch(*args, **kwargs):
            counts['student_adventures_by_ids'] += 1
            return orig_sa_batch(*args, **kwargs)

        monkeypatch.setattr(given.db, 'programs_for_user', tracked_programs_for_user)
        monkeypatch.setattr(given.db, 'last_level_programs_for_user', tracked_last_level)
        monkeypatch.setattr(given.db, 'student_adventure_by_id', tracked_sa_single)
        monkeypatch.setattr(given.db, 'student_adventures_by_ids', tracked_sa_batch)

        response = client.get('/hedy/1')
        assert_html_response(response)
        context = last_template_context(template_variables)

        assert counts['programs_for_user'] == 1
        assert counts['last_level_programs_for_user'] == 0
        assert counts['student_adventure_by_id'] == 0
        assert counts['student_adventures_by_ids'] == 2

        adventures_by_name = {a.short_name: a for a in context['adventures']}
        assert adventures_by_name['print_command'].editor_contents == 'print hi'
        assert adventures_by_name['print_command'].is_checked is True
        assert adventures_by_name['parrot'].editor_contents == 'print squawk'
        assert adventures_by_name['parrot'].is_checked is False

        l1_index = {a['short_name']: a for a in context['adventures_for_index'][1]}
        l2_index = {a['short_name']: a for a in context['adventures_for_index'][2]}
        assert l1_index['print_command']['state'] == 'ticked'
        assert l1_index['parrot']['state'] == 'submitted'
        assert l2_index['ask_command']['state'] == 'ticked'

    def test_hedy_preferential_program_does_not_mutate_index_state(
        self, client, given, template_variables, monkeypatch
    ):
        """Loading a shared program should not overwrite the user's dropdown state."""
        teacher = given.a_teacher_account()
        class_ = given.a_class(teacher['username'])
        given.db.update_class_customizations({
            'id': class_['id'],
            'levels': [1],
            'opening_dates': {},
            'other_settings': [],
            'level_thresholds': {},
            'sorted_adventures': {
                '1': [{'name': 'print_command', 'from_teacher': False}],
            },
        })
        other_user = given.a_student_account()
        shared_prog = given.some_saved_program(
            other_user['username'],
            level=1,
            adventure_name='print_command',
            name='Shared print',
            code='print shared',
            public=1,
            submitted=True,
        )

        student = given.logged_in_as_new_student()
        given.db.add_student_to_class(class_['id'], student['username'])
        given.some_saved_program(
            student['username'],
            level=1,
            adventure_name='print_command',
            name='Own print',
            code='print mine',
            submitted=False,
        )

        sa_single_calls = []
        last_level_calls = []
        monkeypatch.setattr(
            given.db,
            'student_adventure_by_id',
            lambda *a, **kw: sa_single_calls.append(a),
        )
        monkeypatch.setattr(
            given.db,
            'last_level_programs_for_user',
            lambda *a, **kw: last_level_calls.append(a),
        )

        response = client.get(f"/hedy/1/{shared_prog['id']}")
        assert_html_response(response)
        context = last_template_context(template_variables)

        assert sa_single_calls == []
        assert last_level_calls == []

        adventures_by_name = {a.short_name: a for a in context['adventures']}
        assert adventures_by_name['print_command'].editor_contents == 'print shared'
        l1_index = {a['short_name']: a for a in context['adventures_for_index'][1]}
        assert 'state' not in l1_index['print_command']

    def test_hour_of_code_reuses_user_programs_and_batches_student_adventures(
        self, client, given, template_variables, monkeypatch
    ):
        """GET /hour-of-code/<level> queries programs once and batches student_adventures."""
        student = given.logged_in_as_new_student()
        p1 = given.some_saved_program(
            student['username'],
            level=1,
            adventure_name='print_command',
            name='HOC Print',
            code='print hoc',
        )
        given.db.store_student_adventure({
            'id': f"{student['username']}-print_command-1",
            'ticked': True,
            'program_id': p1['id'],
        })

        counts = {'programs_for_user': 0, 'last_level': 0, 'sa_single': 0, 'sa_batch': 0}
        orig_pfu = given.db.programs_for_user
        orig_sa_batch = given.db.student_adventures_by_ids

        monkeypatch.setattr(
            given.db,
            'programs_for_user',
            lambda *a, **kw: (counts.__setitem__('programs_for_user', counts['programs_for_user'] + 1)
                              or orig_pfu(*a, **kw)),
        )
        monkeypatch.setattr(
            given.db,
            'last_level_programs_for_user',
            lambda *a, **kw: counts.__setitem__('last_level', counts['last_level'] + 1) or {},
        )
        monkeypatch.setattr(
            given.db,
            'student_adventure_by_id',
            lambda *a, **kw: counts.__setitem__('sa_single', counts['sa_single'] + 1),
        )
        monkeypatch.setattr(
            given.db,
            'student_adventures_by_ids',
            lambda *a, **kw: (counts.__setitem__('sa_batch', counts['sa_batch'] + 1)
                              or orig_sa_batch(*a, **kw)),
        )

        response = client.get('/hour-of-code')
        assert_html_response(response)
        context = last_template_context(template_variables)

        assert counts['programs_for_user'] == 1
        assert counts['last_level'] == 0
        assert counts['sa_single'] == 0
        assert counts['sa_batch'] == 1
        adventures_by_name = {a.short_name: a for a in context['adventures']}
        assert adventures_by_name['print_command'].editor_contents == 'print hoc'
        assert adventures_by_name['print_command'].is_checked is True


class TestAuthRoutes:
    """Test authentication-related routes."""

    def test_programs_api_save_requires_login(self, client):
        """Saving a program via /programs/ requires authentication."""
        response = client.post_json(
            '/programs/',
            {'code': 'print Hello', 'name': 'My Program', 'level': 1},
            check=False,
        )
        assert response.status_code == 401

    def test_get_program_no_auth(self, client):
        """Test retrieving a program without authentication."""
        response = client.get('/get_saved_program/test', check=False)
        assert response.status_code == 404

    def test_programs_api_delete_requires_login(self, client):
        """Deleting a program via /programs/delete/ requires authentication."""
        response = client.post_json('/programs/delete/', {'id': 'someid'}, check=False)
        assert response.status_code == 401


class TestHeadersAndErrorHandling:
    """Test error handling and header validation."""

    def test_nonexistent_page(self, client):
        """Test accessing a non-existent page."""
        response = client.get('/nonexistent_page', check=False)
        assert response.status_code == 404
        assert response.mimetype == 'text/html'
        assert response.get_data(as_text=True).strip() != ''

    def test_static_css(self, client):
        """Test accessing static CSS files."""
        response = client.get('/static/css/definitely-missing.css', check=False)
        assert response.status_code == 404
        assert response.get_data(as_text=True).strip() != ''

    def test_static_js(self, client):
        """Test accessing static JS files."""
        response = client.get('/static/js/definitely-missing.js', check=False)
        assert response.status_code == 404
        assert response.get_data(as_text=True).strip() != ''

    def test_update_yaml_endpoint_removed_returns_404(self, client):
        """The legacy update_yaml route was removed and should not be routable."""
        response = client.post('/update_yaml', data={'file': 'foo.yaml'}, check=False)
        assert response.status_code in (404, 405)


class TestPublicPages:
    """Test public-facing pages."""

    def test_privacy_page(self, client, template_variables):
        """Test GET /privacy."""
        response = client.get('/privacy')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['page_title']
        assert 'content' in context

    def test_about_page(self, client):
        """Test GET /about."""
        response = client.get('/about', check=False)
        assert response.status_code == 404

    def test_join_page(self, client, template_variables):
        """Test GET /join."""
        response = client.get('/join')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'join'
        assert context['content']


class TestLanguageRoutes:
    """Test language switching and locale handling."""

    def test_switch_language_nl(self, client):
        """Test switching to Dutch language."""
        response = client.get('/nl', check=False)
        assert response.status_code == 404

    def test_switch_language_en(self, client):
        """Test switching to English language."""
        response = client.get('/en', check=False)
        assert response.status_code == 404


class TestLevelRoutes:
    """Test level-specific routes."""

    def test_level_1(self, client, template_variables):
        """Test GET /1 (level 1)."""
        response = client.get('/1', check=False)
        assert response.status_code == 404

    def test_level_5(self, client, template_variables):
        """Test GET /5 (level 5)."""
        response = client.get('/5', check=False)
        assert response.status_code == 404

    def test_level_out_of_range(self, client):
        """Test accessing an out-of-range level."""
        response = client.get('/999', check=False)
        assert response.status_code == 404


class TestAjaxRoutes:
    """Test AJAX endpoints."""

    def test_translate_keywords_missing_fields_returns_400(self, client):
        """translate_keywords returns 400 for malformed request data."""
        response = client.post(
            '/translate_keywords',
            data=json.dumps({'keywords': ['print'], 'lang': 'nl'}),
            content_type='application/json',
            check=False,
        )
        assert response.status_code == 400
        assert response.get_data(as_text=True).strip() != ''


class TestErrorTracking:
    """Test error logging and tracking endpoints."""

    def test_error_list_route(self, client):
        """Test accessing error list (may not exist in all configs)."""
        response = client.get('/list', check=False)
        assert response.status_code == 404

    def test_programs_api_delete_missing_id_returns_400(self, client, given):
        """Deleting a program without id returns validation error."""
        given.logged_in_as_new_teacher()
        response = client.post_json('/programs/delete/', {}, check=False)
        assert response.status_code == 400


class TestParseEndpoint:
    """Test code parsing endpoints."""

    def test_parse_simple_code(self, client):
        """Test basic code parsing with a complete payload."""
        response = client.post(
            '/parse',
            data=json.dumps({'code': 'print Hello', 'level': 1, 'is_debug': False, 'raw': False}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data is not None
        assert 'Code' in data

    def test_parse_by_id(self, client, given):
        """Test parsing code by ID."""
        # Create a program first and login as teacher
        teacher = given.logged_in_as_new_teacher()
        program = given.some_saved_program(teacher['username'], name='test_parse', code='print "hello"', level=1)

        response = client.post(
            '/parse-by-id',
            data=json.dumps({'id': program['id']}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 204

    def test_parse_by_id_not_logged_in_returns_401(self, client):
        """Test /parse-by-id returns 401 when user is not logged in."""
        response = client.post(
            '/parse-by-id',
            data=json.dumps({'id': 'program-id'}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 401

    def test_parse_by_id_invalid_body_type_returns_400(self, client, given):
        """Test /parse-by-id body validation for non-object JSON."""
        given.logged_in_as_new_teacher()
        response = client.post(
            '/parse-by-id',
            data=json.dumps(['not-an-object']),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 400

    def test_parse_by_id_missing_id_returns_400(self, client, given):
        """Test /parse-by-id validation when id is missing."""
        given.logged_in_as_new_teacher()
        response = client.post(
            '/parse-by-id',
            data=json.dumps({}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 400


class TestMachineAndMicrobitFiles:
    """Test machine and microbit file generation routes."""

    def generate_machine_files(self, client, body):
        return client.post(
            '/generate_machine_files',
            data=json.dumps(body),
            content_type='application/json',
            check=False
        )

    def test_generate_machine_files(self, client):
        """Test generating machine files."""
        response = self.generate_machine_files(client, {'points': [[0, 100], [50.5, 100], [50.5, 130]]})
        assert response.status_code == 200
        assert response.mimetype == 'application/zip'
        assert 'attachment' in response.headers['Content-Disposition']
        with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
            assert sorted(zip_file.namelist()) == ['hedy_drawing.dst', 'hedy_drawing.png']

    def test_generate_machine_files_without_points(self, client):
        response = self.generate_machine_files(client, {'points': []})
        assert response.status_code == 200

    def test_generated_machine_files_have_the_same_orientation_as_the_screen(self, client, tmp_path):
        # forward 100, turn right, forward 50
        response = self.generate_machine_files(client, {'points': [[0, 100], [50, 100]]})
        with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
            zip_file.extract('hedy_drawing.dst', tmp_path)

        stitches = pyembroidery.read(str(tmp_path / 'hedy_drawing.dst')).stitches
        xs = [x for x, _, _ in stitches]
        ys = [y for _, y, _ in stitches]
        # pyembroidery has the y-axis pointing down: the turtle first goes up and then to the right
        assert ys[-1] == min(ys) < max(ys)
        assert xs[-1] == max(xs) > min(xs)

    def test_generated_embroidery_has_a_useful_size(self, client, tmp_path):
        # forward 100, turn right, forward 50
        response = self.generate_machine_files(client, {'points': [[0, 100], [50, 100]]})
        with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
            zip_file.extract('hedy_drawing.dst', tmp_path)

        # pyembroidery uses units of 0.1 mm: a turtle step is 0.4 mm and a stitch at most 2 mm
        stitches = [(x, y) for x, y, _ in pyembroidery.read(str(tmp_path / 'hedy_drawing.dst')).stitches]
        xs = [x for x, _ in stitches]
        ys = [y for _, y in stitches]
        assert (max(xs) - min(xs), max(ys) - min(ys)) == (200, 400)
        assert all(abs(x2 - x1) <= 20 and abs(y2 - y1) <= 20 for (x1, y1), (x2, y2) in zip(stitches, stitches[1:]))

    def png_size(self, response):
        with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
            png = zip_file.read('hedy_drawing.png')
        # The width and height are in the IHDR chunk, right after the png signature
        return int.from_bytes(png[16:20], 'big'), int.from_bytes(png[20:24], 'big')

    def test_generated_png_is_bigger_than_the_drawing(self, client):
        # forward 100, turn right, forward 50
        response = self.generate_machine_files(client, {'points': [[0, 100], [50, 100]]})
        width, height = self.png_size(response)
        # The png writer adds a small border around the drawing
        assert 50 * hedy_app.MACHINE_FILES_PNG_SCALE <= width < 50 * hedy_app.MACHINE_FILES_PNG_SCALE + 5
        assert 100 * hedy_app.MACHINE_FILES_PNG_SCALE <= height < 100 * hedy_app.MACHINE_FILES_PNG_SCALE + 5

    def test_generated_png_has_the_same_color_every_time(self, client):
        def png():
            response = self.generate_machine_files(client, {'points': [[0, 100], [50, 100]]})
            with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
                return zip_file.read('hedy_drawing.png')

        assert png() == png()

    def test_generated_png_has_no_transparent_background(self, client):
        response = self.generate_machine_files(client, {'points': [[0, 100], [50, 100]]})
        width, height = self.png_size(response)
        with zipfile.ZipFile(io.BytesIO(response.data)) as zip_file:
            png = zip_file.read('hedy_drawing.png')
        # The pixels are in the IDAT chunk, after its length and type. Every row starts with a filter byte
        idat_length = int.from_bytes(png[33:37], 'big')
        pixels = zlib.decompress(png[41:41 + idat_length])
        row_length = 1 + 4 * width
        alphas = [row[4::4] for row in (pixels[i:i + row_length] for i in range(0, len(pixels), row_length))]
        assert len(alphas) == height
        assert all(alpha > 0 for row in alphas for alpha in row)

    def test_generated_png_of_a_big_drawing_is_not_too_big(self, client):
        response = self.generate_machine_files(client, {'points': [[0, 10000], [5000, 10000]]})
        width, height = self.png_size(response)
        assert width < height <= hedy_app.MACHINE_FILES_PNG_MAX_SIZE + 5

    @pytest.mark.parametrize('body', [
        {'code': 'forward 100', 'level': 1, 'lang': 'en'},
        {'points': 'forward 100'},
        {'points': [[0, 100, 5]]},
        {'points': [['0', 100]]},
        {'points': [[True, 100]]},
        {'points': [[0, 100]] * (hedy_app.MACHINE_FILES_MAX_POINTS + 1)},
    ])
    def test_generate_machine_files_with_invalid_points_returns_error(self, client, body):
        response = self.generate_machine_files(client, body)
        assert response.status_code == 400
        assert response.get_json()['error']

    def test_generate_microbit_files(self, client):
        """Test generating microbit files."""
        # MICROBIT_FEATURE is false by default
        response = client.post(
            '/generate_microbit_files',
            data=json.dumps({'code': 'print "hello"', 'level': 1, 'lang': 'en'}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 403
        assert response.get_json()['message']

    def test_generate_microbit_files_feature_enabled_returns_200(self, client, monkeypatch):
        """When enabled, generate_microbit_files returns a success payload."""
        monkeypatch.setattr(hedy_app, 'MICROBIT_FEATURE', True)
        monkeypatch.setattr(
            hedy_app.hedy,
            'transpile_and_return_python',
            lambda code, level: 'print("ok")',
            raising=False,
        )
        monkeypatch.setattr(hedy_app, 'save_transpiled_code_for_microbit', lambda transpiled: None)

        response = client.post(
            '/generate_microbit_files',
            data=json.dumps({'code': 'print "hello"', 'level': 1}),
            content_type='application/json',
            check=False,
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body['microbit'] is True
        assert body['filename'] == 'Micro-bit.py'

    def test_download_microbit_files_feature_enabled_returns_200(self, client, monkeypatch):
        """When enabled, download_microbit_files responds successfully."""
        monkeypatch.setattr(hedy_app, 'MICROBIT_FEATURE', True)
        monkeypatch.setattr(hedy_app, 'flash_micro_bit', lambda: None)
        monkeypatch.setattr(
            hedy_app,
            'send_file',
            lambda *args, **kwargs: hedy_app.make_response({'download': 'ok'}, 200),
        )

        response = client.get('/download_microbit_files/', check=False)
        assert response.status_code == 200
        assert response.get_json()['download'] == 'ok'

    def test_download_microbit_files(self, client):
        """Test downloading microbit files."""
        response = client.get('/download_microbit_files/test', check=False)
        assert response.status_code == 404


class TestErrorReporting:
    """Test error reporting endpoints."""

    def test_report_error(self, client):
        """Test reporting a parse error."""
        response = client.post(
            '/report_error',
            data=json.dumps({'message': 'test error', 'level': 1}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 200
        assert response.get_data(as_text=True) == 'logged'

    def test_client_exception(self, client):
        """Test client-side exception reporting."""
        response = client.post(
            '/client_exception',
            data=json.dumps({'message': 'client error'}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 500
        assert response.get_data(as_text=True) == 'logged'


class TestVersion:
    """Test version endpoint."""

    def test_version_endpoint(self, client, template_variables):
        """Test GET /version."""
        response = client.get('/version', check=False)
        assert response.status_code == 200
        context = last_template_context(template_variables)
        assert 'app_name' in context
        assert 'commit' in context


class TestCommands:
    """Test command/keyword endpoints."""

    def test_commands_endpoint_renders_program_commands(self, client, given, template_variables):
        """Test /commands/<id> renders commands for a saved program."""
        teacher = given.logged_in_as_new_teacher()
        program = given.some_saved_program(teacher['username'], name='command_test', code='print hello', level=1)
        response = client.get(f'/commands/{program["id"]}')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['commands']


class TestProgramsListing:
    """Test programs listing endpoint."""

    def test_programs_list_not_logged_in_redirects(self, client):
        """Test /programs redirects when user is not logged in."""
        response = client.get('/programs', check=False)
        assert response.status_code == 302

    def test_programs_list(self, client, given):
        """Test /programs endpoint."""
        given.logged_in_as_new_teacher()
        response = client.get('/programs', check=False)
        assert response.status_code == 200

    def test_programs_with_offset(self, client, given):
        """Test /programs with offset parameter."""
        given.logged_in_as_new_teacher()
        response = client.get('/programs?offset=0&limit=5', check=False)
        assert response.status_code == 200


class TestHourOfCode:
    """Test Hour of Code routes."""

    def test_hour_of_code_default(self, client, template_variables):
        """Test /hour-of-code (default level)."""
        response = client.get('/hour-of-code')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'Hour of Code'
        assert context['level'] == 1

    def test_hour_of_code_level(self, client, template_variables):
        """Test /hour-of-code/<level>."""
        response = client.get('/hour-of-code/5')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['level'] == 5
        assert context['javascript_page_options']['page'] == 'code'

    def test_ontrack_default(self, client):
        """Test /ontrack (default level)."""
        response = client.get('/ontrack', check=False)
        assert response.status_code == 308

    def test_ontrack_with_level(self, client):
        """Test /ontrack/3."""
        response = client.get('/ontrack/3', check=False)
        assert response.status_code == 404

    def test_onlinemasters_default(self, client):
        """Test /onlinemasters (default level)."""
        response = client.get('/onlinemasters', check=False)
        assert response.status_code == 308

    def test_onlinemasters_with_level(self, client):
        """Test /onlinemasters/7."""
        response = client.get('/onlinemasters/7', check=False)
        assert response.status_code == 308


class TestHedyEditor:
    """Test Hedy editor routes with different variations."""

    def test_hedy_default(self, client, template_variables):
        """Test /hedy (default level 1)."""
        response = client.get('/hedy')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'hedy'
        assert context['level'] == 1

    def test_hedy_specific_level(self, client, template_variables):
        """Test /hedy with specific level."""
        response = client.get('/hedy/3')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'hedy'
        assert context['level'] == 3

    def test_hedy_with_program_id(self, client):
        """Test /hedy/<level>/<program_id>."""
        program_id = uuid.uuid4().hex
        response = client.get(f'/hedy/2/{program_id}', check=False)
        assert response.status_code == 404

    def test_hedy_view_redesign_not_logged_in_returns_401(self, client):
        """Test /hedy/<id>/view/redesign returns 401 when user is not logged in."""
        response = client.get('/hedy/invalid_id/view/redesign', check=False)
        assert response.status_code == 401

    def test_hedy_view_default(self, client, given):
        """Test viewing program in default view."""
        teacher = given.logged_in_as_new_teacher()
        program = given.some_saved_program(teacher['username'], name='view_test', code='print "hello"', level=1)
        response = client.get(f'/hedy/{program["id"]}/view', check=False)
        assert response.status_code == 200

    def test_hedy_view_redesign_default(self, client, given, template_variables):
        """Test viewing program in redesigned view."""
        teacher = given.logged_in_as_new_teacher()
        class_ = given.a_class(teacher['username'])
        given.db.add_student_to_class(class_['id'], teacher['username'])
        teacher_adventure = given.some_saved_adventure(teacher['username'], level='1')
        program = given.some_saved_program(
            teacher['username'],
            name='view_redesign_test',
            code='print "hello"',
            level=1,
            adventure_name=teacher_adventure['id'],
        )
        response = client.get(f'/hedy/{program["id"]}/view/redesign', check=False)
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['editor_readonly'] is True
        assert context['program']['id'] == program['id']
        assert context['javascript_page_options']['page'] == 'view-program'

    def test_hedy_view_not_logged_in_returns_401(self, client):
        """Test /hedy/<id>/view returns 401 when user is not logged in."""
        response = client.get('/hedy/invalid_id/view', check=False)
        assert response.status_code == 401

    def test_hedy_view_redesign_missing_program_logged_in_returns_404(self, client, given):
        """Test /hedy/<id>/view/redesign returns 404 for missing program when logged in."""
        given.logged_in_as_new_teacher()
        response = client.get('/hedy/invalid_id/view/redesign', check=False)
        assert response.status_code == 404

    def test_hedy_view_missing_program_logged_in_returns_404(self, client, given):
        """Test /hedy/<id>/view returns 404 for missing program when logged in."""
        given.logged_in_as_new_teacher()
        response = client.get('/hedy/invalid_id/view', check=False)
        assert response.status_code == 404

    def test_get_current_user_program_permissions_none_program_returns_none(self):
        """Guard against callers passing a missing program object."""
        assert hedy_app.get_current_user_program_permissions(None) is None


class TestAdventures:
    """Test adventure/exercise routes."""

    def test_adventure_with_teacher_created_adventure_renders(self, client, given, template_variables):
        """Teacher-created adventures can be rendered in the public adventure route."""
        teacher = given.logged_in_as_new_teacher()
        adventure = given.some_saved_adventure(teacher['username'], name='custom-adventure', level='2', levels=['2'])
        response = client.get(f'/adventure/{adventure["name"]}/2')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['specific_adventure'] is True
        assert context['level'] == 2
        assert context['initial_adventure'].name == adventure['name']
        assert context['initial_adventure'].save_name

    def test_adventure_default(self, client):
        """Test /adventure/<name>."""
        response = client.get('/adventure/intro', check=False)
        assert response.status_code == 404

    def test_adventure_with_level(self, client):
        """Test /adventure/<name>/<level>."""
        response = client.get('/adventure/intro/3', check=False)
        assert response.status_code == 404

    def test_adventure_with_mode(self, client):
        """Test /adventure/<name>/<level>/<mode>."""
        response = client.get('/adventure/intro/2/instructions', check=False)
        assert response.status_code == 404


class TestRenderCode:
    """Test code rendering endpoints."""

    def test_render_code_success_renders_editor_context(self, client, template_variables):
        """Valid render_code requests return the editor page with expected context."""
        response = client.get('/render_code/1/?code=print%20Hello')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['specific_adventure'] is True
        assert context['level'] == 1
        assert context['javascript_page_options']['page'] == 'view_adventure'

    def test_render_code(self, client):
        """Test /render_code/<level>/."""
        response = client.get('/render_code/1/', check=False)
        assert response.status_code == 400


class TestEmbedded:
    """Test embedded editor route."""

    def test_embedded_editor(self, client, template_variables):
        """Test /embedded/<level>."""
        response = client.get('/embedded/2')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['level'] == 2
        assert context['fullWidth'] is False
        assert context['javascript_page_options']['page'] == 'view-program'


class TestAdventureOutput:
    # The demo adventure in content/adventures/en.yaml
    ADVENTURE = 'recreate_program'
    LEVEL = 6
    HIDDEN_LINE = "Do you like ice cream? yes or no"

    def adventure_from(self, template_variables):
        adventures = last_template_context(template_variables)['adventures']
        return next(a for a in adventures if a.short_name == self.ADVENTURE)

    def test_flag_is_read_from_english_content(self):
        assert hedy_app.adventure_shows_output(self.ADVENTURE, self.LEVEL)
        assert not hedy_app.adventure_shows_output(self.ADVENTURE, self.LEVEL + 1)
        assert not hedy_app.adventure_shows_output('restaurant', self.LEVEL)
        assert not hedy_app.adventure_shows_output('no_such_adventure', self.LEVEL)

    def test_first_code_block(self):
        assert hedy_app.first_code_block("Text\n```\nprint hi\nprint bye\n```\nMore") == 'print hi\nprint bye'
        assert hedy_app.first_code_block("print hi") == 'print hi'

    def test_code_page_does_not_contain_hidden_program(self, client, template_variables):
        response = client.get(f'/hedy/{self.LEVEL}')
        html = response.get_data(as_text=True)

        adventure = self.adventure_from(template_variables)
        assert adventure.output_only is True
        assert adventure.example_code == ''
        assert adventure.solutions == []
        assert f'/adventure-output/{self.ADVENTURE}/{self.LEVEL}' in html
        assert self.HIDDEN_LINE not in html

    def test_teacher_gets_hidden_program_as_solution(self, client, given, template_variables):
        given.logged_in_as_new_teacher()
        client.get(f'/hedy/{self.LEVEL}')

        adventure = self.adventure_from(template_variables)
        assert adventure.output_only is True
        assert adventure.example_code == ''
        assert self.HIDDEN_LINE in adventure.solutions[0].code

    def test_output_page_runs_hidden_program(self, client, template_variables):
        response = client.get(f'/adventure-output/{self.ADVENTURE}/{self.LEVEL}')
        assert_html_response(response)

        context = last_template_context(template_variables)
        assert context['outputOnly'] is True
        assert context['run'] is True
        options = context['javascript_page_options']
        assert options['page'] == 'view-program'
        assert options['level'] == self.LEVEL
        assert options['ignore_debug_line'] is True
        # Without the markdown fences, and with the keywords filled in
        assert options['code'].startswith("name is ask 'What is your name?'\n")
        assert self.HIDDEN_LINE in options['code']
        assert not options['code'].endswith('```')

    def test_output_page_keeps_user_logged_in(self, client, given):
        user = given.logged_in_as_new_student()
        client.get(f'/adventure-output/{self.ADVENTURE}/{self.LEVEL}')

        with client.client.session_transaction() as sess:
            assert sess['user']['username'] == user['username']

    def given_dutch_translation(self, monkeypatch, **level_fields):
        """Replace the Dutch adventures with a translation of the demo adventure."""
        level = {
            'story_text': 'Maak dit programma na!',
            'example_code': "```\nnaam {is} {ask} 'Hoe heet jij?'\n{print} naam\n```",
            **level_fields,
        }
        dutch = {'adventures': {self.ADVENTURE: {
            'name': 'maak het na!', 'default_save_name': 'Namaken', 'description': '',
            'levels': {self.LEVEL: level},
        }}}
        monkeypatch.setattr(hedy_app.ADVENTURES['nl'], '_file', dutch)

    def test_output_page_runs_translated_program(self, client, monkeypatch, template_variables):
        self.given_dutch_translation(monkeypatch)
        client.get(f'/adventure-output/{self.ADVENTURE}/{self.LEVEL}?language=nl&keyword_language=nl')

        code = last_template_context(template_variables)['javascript_page_options']['code']
        assert code == "naam is vraag 'Hoe heet jij?'\nprint naam"

    def test_translated_program_is_hidden_on_code_page(self, client, monkeypatch, template_variables):
        self.given_dutch_translation(monkeypatch)
        response = client.get(f'/hedy/{self.LEVEL}?language=nl')

        adventure = self.adventure_from(template_variables)
        assert adventure.name == 'maak het na!'
        assert adventure.output_only is True
        assert adventure.example_code == ''
        assert 'Hoe heet jij?' not in response.get_data(as_text=True)

    @pytest.mark.parametrize('dutch_flag', [{}, {'show_output': 'Waar'}])
    def test_translation_cannot_reveal_the_program(self, client, monkeypatch, template_variables, dutch_flag):
        """A translation that leaves out the flag, or translates its value, still hides the program."""
        self.given_dutch_translation(monkeypatch, **dutch_flag)
        response = client.get(f'/hedy/{self.LEVEL}?language=nl')

        assert self.adventure_from(template_variables).output_only is True
        assert 'Hoe heet jij?' not in response.get_data(as_text=True)

    def test_untranslated_level_falls_back_to_english_program(self, client, monkeypatch, template_variables):
        self.given_dutch_translation(monkeypatch, example_code='')
        client.get(f'/adventure-output/{self.ADVENTURE}/{self.LEVEL}?language=nl&keyword_language=en')

        code = last_template_context(template_variables)['javascript_page_options']['code']
        assert self.HIDDEN_LINE in code

    def test_output_page_is_only_for_hidden_programs(self, client):
        response = client.get(f'/adventure-output/restaurant/{self.LEVEL}', check=False)
        assert response.status_code == 404
        response = client.get(f'/adventure-output/{self.ADVENTURE}/{self.LEVEL + 1}', check=False)
        assert response.status_code == 404


class TestCheatsheet:
    """Test cheatsheet routes."""

    def test_cheatsheet_default(self, client, template_variables):
        """Test /cheatsheet/ (default level)."""
        response = client.get('/cheatsheet/')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['level'] == 1
        assert context['commands']

    def test_cheatsheet_level(self, client, template_variables):
        """Test /cheatsheet/<level>."""
        response = client.get('/cheatsheet/5')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['level'] == 5
        assert context['commands']


class TestSlides:
    """Test slides endpoint."""

    def test_slides_default(self, client):
        """Test /slides (default level)."""
        response = client.get('/slides')
        assert_html_response(response)

    def test_slides_with_level(self, client):
        """Test /slides/<level>."""
        response = client.get('/slides/4')
        assert_html_response(response)


class TestPublicPages2:
    """Additional public page tests."""

    def test_learn_more(self, client, template_variables):
        """Test /learn-more."""
        response = client.get('/learn-more')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'learn-more'
        assert context['content']

    def test_start_page(self, client, template_variables):
        """Test /start."""
        response = client.get('/start')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'start'
        assert context['content']

    def test_subscribe(self, client, template_variables):
        """Test /subscribe."""
        response = client.get('/subscribe')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'subscribe'

    def test_kerndoelen(self, client):
        """Test /kerndoelen."""
        response = client.get('/kerndoelen', check=False)
        assert response.status_code == 200

    def test_research(self, client):
        """Test /research/<filename>."""
        response = client.get('/research/test.pdf', check=False)
        assert response.status_code == 404

    def test_favicon(self, client):
        """Test /favicon.ico."""
        response = client.get('/favicon.ico', check=False)
        assert response.status_code == 404

    def test_index_html(self, client, template_variables):
        """Test /index.html."""
        response = client.get('/index.html')
        assert_html_response(response)
        context = last_template_context(template_variables)
        assert context['current_page'] == 'start'


class TestLanguageAndLocale:
    """Test language switching and locale handling."""

    def test_change_language_post(self, client):
        """Test changing language via POST."""
        response = client.post(
            '/change_language',
            data=json.dumps({'lang': 'nl'}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 200

    def test_translate_keywords(self, client):
        """Test /translate_keywords endpoint."""
        response = client.post(
            '/translate_keywords',
            data=json.dumps({'code': 'print hello', 'start_lang': 'en', 'goal_lang': 'nl', 'level': 1}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 200
        body = response.get_json()
        assert isinstance(body, dict)
        assert 'code' in body

    def test_main_page_with_different_locales(self, client):
        """Test main page with different languages."""
        for lang in ['en', 'nl', 'es', 'fr', 'de']:
            response = client.get(f'/?language={lang}', check=False)
            assert response.status_code == 200


class TestSessionAndLogging:
    """Test session and logging endpoints."""

    def test_query_logs_endpoint_valid_teacher_request_returns_200(self, client, given, monkeypatch):
        """Authorized teacher log queries with valid class/student filters succeed."""
        teacher = given.logged_in_as_new_teacher()
        student = given.a_student_account()
        class_ = given.a_class(teacher['username'])
        given.db.add_student_to_class(class_['id'], student['username'])

        monkeypatch.setattr(
            hedy_app.log_fetcher,
            'query',
            lambda body: ('exec-1', 'SUCCEEDED'),
        )

        response = client.post(
            '/logs/query',
            data=json.dumps({'class_id': class_['id'], 'username': student['username']}),
            content_type='application/json',
            check=False,
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['query_execution_id'] == 'exec-1'
        assert data['query_status'] == 'SUCCEEDED'

    def test_logs_results_endpoint_teacher_returns_results(self, client, given, monkeypatch):
        """Authorized users can fetch query results payloads."""
        given.logged_in_as_new_teacher()

        monkeypatch.setattr(
            hedy_app.log_fetcher,
            'get_query_results',
            lambda execution_id, next_token: ([{'line': 1}], 'next-page-token'),
        )

        response = client.get('/logs/results?query_execution_id=exec-1', check=False)
        assert response.status_code == 200
        data = response.get_json()
        assert data['data'] == [{'line': 1}]
        assert data['next_token'] == 'next-page-token'

    def test_session_test_endpoint(self, client):
        """Test /session_test endpoint."""
        response = client.get('/session_test', check=False)
        assert response.status_code == 200

    def test_session_main_endpoint(self, client):
        """Test /session_main endpoint."""
        response = client.get('/session_main', check=False)
        assert response.status_code == 200

    def test_query_logs_endpoint_requires_class_and_username_for_teacher(self, client, given):
        """Test /logs/query returns 401 for teacher requests missing required fields."""
        given.logged_in_as_new_teacher()
        response = client.post(
            '/logs/query',
            data=json.dumps({}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 401

    def test_query_logs_endpoint_not_logged_in_returns_401(self, client):
        """Test /logs/query returns 401 when user is not logged in."""
        response = client.post(
            '/logs/query',
            data=json.dumps({}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 401

    def test_query_logs_endpoint_invalid_class_for_teacher_returns_401(self, client, given):
        """Test /logs/query returns 401 when teacher queries a class they don't own."""
        given.logged_in_as_new_teacher()
        response = client.post(
            '/logs/query',
            data=json.dumps({'class_id': 'missing-class-id', 'username': 'student1'}),
            content_type='application/json',
            check=False
        )
        assert response.status_code == 401

    def test_logs_results_endpoint_not_logged_in_returns_401(self, client):
        """Test /logs/results returns 401 when user is not logged in."""
        response = client.get('/logs/results', check=False)
        assert response.status_code == 401


class TestMyProfile:
    """Test my profile page."""

    def test_my_profile_not_logged_in_redirects(self, client):
        """Test /my-profile redirects when user is not logged in."""
        response = client.get('/my-profile', check=False)
        assert response.status_code == 302

    def test_my_profile_authenticated(self, client, given):
        """Test /my-profile with authentication."""
        given.logged_in_as_new_teacher()
        response = client.get('/my-profile', check=False)
        assert response.status_code == 200
