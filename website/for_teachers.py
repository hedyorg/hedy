import collections
from difflib import SequenceMatcher
import functools
import math
import os
import re
import time
import uuid
from urllib.parse import quote
from venv import logger

from bs4 import BeautifulSoup
from flask import g, make_response, request, session, url_for, redirect
from jinja_partials import render_partial
from markupsafe import escape
from website import hedy_website_utils
from website.flask_helpers import gettext_with_fallback as gettext
import jinja_partials

import hedy
import website_content as hedy_content
import hedyweb
import utils
from hedy.safe_format import safe_format
from datetime import date, datetime

from website.server_types import SortedAdventure
from website.flask_helpers import render_template
from website.newsletter import add_class_customized_to_subscription
from website.auth import (
    has_invalid_username_characters,
    is_admin,
    is_teacher,
    is_super_teacher,
    requires_login,
    requires_teacher,
    store_new_student_account,
)
from .database import Database
from .auth_pages import AuthModule
from .website_module import WebsiteModule, route
from website.frontend_types import halve_adventure_content

ADVENTURES = collections.defaultdict(hedy_content.NoSuchAdventure)
for lang in hedy_content.ALL_LANGUAGES.keys():
    ADVENTURES[lang] = hedy_content.Adventures(lang)

SLIDES = collections.defaultdict(hedy_content.NoSuchSlides)
for lang in hedy_content.ALL_LANGUAGES.keys():
    SLIDES[lang] = hedy_content.Slides(lang)


WORKBOOKS = collections.defaultdict(hedy_content.NoSuchWorkbooks)
for lang in hedy_content.ALL_LANGUAGES.keys():
    WORKBOOKS[lang] = hedy_content.Workbooks(lang)


def _teacher_guide_level_list(content):
    """Return the levels of the one teacher guide section that has them."""
    for section in content.get("teacher-guide") or []:
        if isinstance(section, dict) and isinstance(section.get("levels"), list):
            return section["levels"]
    return []


def teacher_guide_levels(language):
    """Return the per-level content of the teacher guide, one entry per Hedy level.

    Weblate translates the *value* of every field it is given, `key` and `level`
    included, so neither can be used to look anything up: in most languages the
    section key reads something like `häufige_fehler`, and the `level` fields come
    back empty. Position is the only thing a translation is guaranteed to preserve,
    so a level is found by its index in the list.

    Fields that a translation does not have fall back to English, because
    `PageTranslations` merges only the top-level keys: a language that has any
    teacher guide at all shadows the English one completely, so content added here
    would be invisible everywhere else until Weblate has been around.
    """
    translations = hedyweb.PageTranslations("for-teachers")
    english = _teacher_guide_level_list(translations.get_page_translations("en"))
    translated = _teacher_guide_level_list(translations.get_page_translations(language))

    # The guide still carries entries for levels that Hedy has since dropped, and the manual
    # shows all of them, so follow the content rather than HEDY_MAX_LEVEL -- but never return
    # fewer entries than there are levels, so that indexing by level is always safe.
    count = max(len(english), hedy.HEDY_MAX_LEVEL)

    levels = []
    for index in range(count):
        en_level = english[index] if index < len(english) else {}
        level = translated[index] if index < len(translated) else {}
        if not isinstance(en_level, dict):
            en_level = {}
        if not isinstance(level, dict):
            level = {}
        levels.append({
            "level": index + 1,
            "concepts_and_changes": (level.get("concepts_and_changes")
                                     or en_level.get("concepts_and_changes") or ""),
            "sections": level.get("sections") or en_level.get("sections") or [],
        })
    return levels


# How many rows of the grading table one page shows. Every row costs the browser markup,
# a fold handler and a checkbox to wire up, and a class of twenty students can have many
# hundreds of submitted programs.
GRADING_PAGE_SIZE = 25


class ForTeachersModule(WebsiteModule):
    def __init__(self, db: Database, auth: AuthModule):
        super().__init__("teachers", __name__, url_prefix="/for-teachers")
        self.db = db
        self.auth = auth

    @route("/", methods=["GET"])
    @requires_teacher
    def for_teachers_page(self, user):
        welcome_teacher = session.get("welcome-teacher") or False
        session.pop("welcome-teacher", None)

        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        class_customizations = [
            self.db.get_class_customizations(_class["id"]) for _class in teacher_classes
        ]
        class_customizations_dict = {}
        for customizations in class_customizations:
            if not customizations or "id" not in customizations:
                continue
            class_customizations_dict[customizations["id"]] = customizations
        class_customizations = class_customizations_dict
        adventures = []
        teacher_adventures = self.db.get_teacher_adventures(user["username"])
        # Get the adventures that are created by my second teachers.
        second_teacher_adventures = self.db.get_second_teacher_adventures(teacher_classes, user["username"])
        for adventure in list(teacher_adventures) + second_teacher_adventures:
            adventures.append(
                {
                    "id": adventure.get("id"),
                    "name": adventure.get("name"),
                    "creator": adventure.get("creator"),
                    "author": adventure.get("author"),
                    "date": utils.localized_date_format(adventure.get("date")),
                    "level": adventure.get("level"),
                    "levels": adventure.get("levels"),
                    "why": adventure.get("why"),
                    "why_class": render_why_class(adventure),
                }
            )

        return render_template(
            "for-teachers/for-teachers.html",
            current_page="for-teachers",
            page_title=gettext("title_for-teacher"),
            teacher_classes=teacher_classes,
            teacher_adventures=adventures,
            welcome_teacher=welcome_teacher,
            javascript_page_options=dict(
                page='for-teachers',
                welcome_teacher=welcome_teacher,
            ))

    @route("/teaching-materials", methods=["GET"])
    def get_teaching_materials(self):
        return render_template(
            "for-teachers/teaching-materials.html",
            current_page="for-teachers",
            page_title=gettext("teaching_materials"),
            levels=list(range(1, hedy.HEDY_MAX_LEVEL + 1)))

    @route("/teaching-materials/<level>", methods=["GET"])
    def get_teaching_materials_for_level(self, level):
        """Render the page that gathers everything a teacher needs to prepare one level."""
        try:
            selected_level = int(level)
        except ValueError:
            return utils.error_page(error=404, ui_message="Level does not exist")

        if not 1 <= selected_level <= hedy.HEDY_MAX_LEVEL:
            return utils.error_page(error=404, ui_message="Level does not exist")

        # Not every level has every material in every language, and we do not want to
        # send teachers to a page that will 404 on them.
        keyword_language = request.args.get("keyword_language", default=g.keyword_lang, type=str)
        has_slides = bool(SLIDES[g.lang].get_slides_for_level(selected_level, keyword_language))
        has_workbook = bool(WORKBOOKS[g.lang].get_workbook_for_level(selected_level, keyword_language))

        level_guide = teacher_guide_levels(g.lang)[selected_level - 1]
        level_guide = hedy_content.deep_translate_keywords(level_guide, keyword_language)

        return render_template(
            "for-teachers/teaching-materials-level.html",
            current_page="for-teachers",
            page_title=gettext("teaching_materials"),
            levels=list(range(1, hedy.HEDY_MAX_LEVEL + 1)),
            selected_level=selected_level,
            has_slides=has_slides,
            has_workbook=has_workbook,
            # Named apart from the macros of the same name that the template imports.
            level_concepts_and_changes=level_guide["concepts_and_changes"],
            common_mistakes_sections=level_guide["sections"])

    @route("/slides", methods=["GET"])
    def get_slides_overview(self):
        return self._render_slides_page(None)

    @route("/slides/<level>", methods=["GET"])
    def get_slides_for_level(self, level):
        return self._render_slides_page(level)

    def _render_slides_page(self, level):
        """Render the slides overview: a list of every level that has slides, plus a preview of one of them."""
        keyword_language = request.args.get('keyword_language', default=g.keyword_lang, type=str)
        levels = [lvl for lvl in range(hedy.HEDY_MAX_LEVEL + 1)
                  if SLIDES[g.lang].get_slides_for_level(lvl, keyword_language)]
        if not levels:
            return utils.error_page(error=404, ui_message="Slides do not exist!")

        if level is None:
            selected_level = levels[0]
        else:
            try:
                selected_level = int(level)
            except ValueError:
                return utils.error_page(error=404, ui_message="Slides do not exist!")
            if selected_level not in levels:
                return utils.error_page(error=404, ui_message="Slides do not exist!")

        return render_template(
            "for-teachers/slides.html",
            current_page="for-teachers",
            page_title=gettext("slides"),
            levels=levels,
            selected_level=selected_level)

    @route("/redesign", methods=["GET"])
    @requires_teacher
    def for_teachers_page_redesign(self, user):
        return redirect("/for-teachers/")

    @route("/redesign/<path:subpath>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def redirect_redesign_paths(self, subpath):
        query_suffix = f"?{request.query_string.decode('utf-8')}" if request.query_string else ""
        return redirect(f"/for-teachers/{subpath}{query_suffix}", code=307)

    @route("/adventures", methods=["GET"])
    @requires_teacher
    def for_teachers_adventures_page(self, user):
        return render_template(
            "for-teachers/adventures.html",
            current_page="for-teachers",
            page_title=gettext("adventures"),
            user=user,
        )

    def _get_my_adventures(self, user):
        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        class_names_by_id = {
            teacher_class.get("id"): teacher_class.get("name")
            for teacher_class in teacher_classes
            if teacher_class.get("id")
        }

        my_adventures = []
        teacher_adventures = self.db.get_teacher_adventures(user["username"])
        for adventure in teacher_adventures:
            levels = adventure.get("levels") or []
            if levels:
                if len(levels) > 3:
                    displayed_levels = ", ".join(str(level) for level in levels[:3])
                    level_display = f"{displayed_levels}..."
                else:
                    level_display = ", ".join(str(level) for level in levels)
            elif adventure.get("level"):
                level_display = str(adventure.get("level"))
            else:
                level_display = "-"

            adventure_classes = adventure.get("classes") or []
            used_in = [
                class_names_by_id[class_id]
                for class_id in adventure_classes
                if class_id in class_names_by_id
            ]

            my_adventures.append(
                {
                    "id": adventure.get("id"),
                    "name": adventure.get("name"),
                    "level_display": level_display,
                    "date": utils.localized_date_format(adventure.get("date")),
                    "used_in": ", ".join(used_in) if used_in else "-",
                    "public": bool(adventure.get("public")),
                }
            )

        return my_adventures

    @route("/adventures/manage", methods=["GET"])
    @requires_teacher
    def for_teachers_my_adventures_page(self, user):
        return render_template(
            "for-teachers/my-adventures.html",
            current_page="for-teachers",
            page_title=gettext("my_adventures"),
            my_adventures=self._get_my_adventures(user),
            user=user,
            javascript_page_options=dict(
                page="my-adventures",
            ),
        )

    def _delete_my_adventure_and_render_table(self, user, adventure_id):
        adventure = self.db.get_adventure(adventure_id)
        if not adventure:
            return utils.error_page(error=404, ui_message=gettext("retrieve_adventure_error"))
        if adventure.get("creator") != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        self.db.delete_adventure(adventure_id)

        tags = self.db.read_tags(adventure.get("tags", []))
        for tag in tags:
            tagged_in = [tagged_adventure for tagged_adventure in tag["tagged_in"]
                         if tagged_adventure["id"] != adventure_id]
            if len(tag["tagged_in"]) != len(tagged_in):
                self.db.update_tag(tag["id"], {"tagged_in": tagged_in})

        return render_partial(
            "for-teachers/my-adventures-table.html",
            my_adventures=self._get_my_adventures(user),
        )

    @route("/adventures/<adventure_id>/remove-modal", methods=["GET"])
    @requires_teacher
    def get_remove_adventure_modal(self, user, adventure_id):
        adventure = self.db.get_adventure(adventure_id)
        if not adventure:
            return utils.error_page(error=404, ui_message=gettext("retrieve_adventure_error"))
        if adventure.get("creator") != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        return render_partial(
            "modal/htmx-modal-confirm.html",
            modal_text=gettext("delete_adventure_prompt"),
            htmx_endpoint=f"/for-teachers/adventures/{adventure_id}/remove",
            htmx_target="#my-adventures-table-wrapper",
            htmx_swap="outerHTML",
            confirm_button_label=gettext("remove"),
            confirm_button_class="red-btn-new",
            modal_title=gettext("remove"),
            modal_title_name=adventure.get("name", ""),
            modal_variant="redesign",
        )

    @route("/adventures/<adventure_id>/remove", methods=["POST"])
    @requires_teacher
    def remove_my_adventure(self, user, adventure_id):
        return self._delete_my_adventure_and_render_table(user, adventure_id)

    @route("/adventures/<adventure_id>", methods=["DELETE"])
    @requires_teacher
    def delete_my_adventure(self, user, adventure_id):
        return self._delete_my_adventure_and_render_table(user, adventure_id)

    @route("/workbooks/<level>", methods=["GET"])
    def get_workbooks(self, level):
        try:
            level = int(level)
        except ValueError:
            return utils.error_page(error=404, ui_message="Workbook does not exist")

        keyword_language = request.args.get('keyword_language', default=g.keyword_lang, type=str)
        workbook_for_level = WORKBOOKS[g.lang].get_workbook_for_level(level, keyword_language)
        if not workbook_for_level:
            return utils.error_page(error=404, ui_message="Workbook does not exist")

        prepare_workbook_for_template(workbook_for_level)

        return render_template("workbooks.html",
                               current_page="teacher-manual",
                               level=level,
                               page_title=f'Workbook {level}',
                               workbooks=[(level, workbook_for_level)])

    @route("/workbooks/all", methods=["GET"])
    def all_workbooks(self):
        keyword_language = request.args.get('keyword_language', default=g.keyword_lang, type=str)
        workbooks = []
        level = 1
        while True:
            workbook = WORKBOOKS[g.lang].get_workbook_for_level(level, keyword_language)
            if not workbook:
                break

            prepare_workbook_for_template(workbook)

            workbooks.append((level, workbook))
            level += 1

        return render_template("workbooks.html",
                               current_page="teacher-manual",
                               level=level,
                               page_title='All workbooks',
                               workbooks=workbooks)

    @route("/manual", methods=["GET"])
    def get_teacher_manual(self):
        translations = hedyweb.PageTranslations("for-teachers")
        content = translations.get_page_translations(g.lang)
        english = translations.get_page_translations('en')

        # Code very defensively around types here -- Weblate has a tendency to mess up the YAML,
        # so the structure cannot be trusted.
        page_title = content.get('title', '')
        guide = content['teacher-guide']
        english_guide = english['teacher-guide']

        sections = []
        for i, section in enumerate(guide):
            if not isinstance(section, dict):
                continue

            # Weblate translates the value of `key` along with everything else, so in several
            # languages a section is called `häufige_fehler` or `erreurs_courantes`. The anchors
            # are built from the English key instead, so that a link into the manual points at
            # the same section in every language.
            key = english_guide[i].get('key', '') if i < len(english_guide) else section.get('key', '')
            key = key or f'section-{i + 1}'

            # Some sections have 'subsections', others have 'levels'. We're going to treat them
            # ~the same. Give levels a 'title' field as well (doesn't have it in the YAML).
            subsections = section.get('subsections') or []
            for subsection in subsections:
                subsection.setdefault('title', '')
            # The per-level entries are rebuilt from scratch rather than read off this section,
            # so that every language gets the same 18 levels with English as a fallback, and so
            # that the titles below are not written back into the cached YAML.
            levels = teacher_guide_levels(g.lang) if section.get('levels') else []
            for level in levels:
                level['title'] = gettext('level') + ' ' + str(level['level'])

            sections.append(dict(
                key=key,
                title=section.get('title', ''),
                intro=section.get('intro'),
                subsections=subsections,
                levels=hedy_content.deep_translate_keywords(levels, g.keyword_lang),
            ))

        if not sections:
            return utils.error_page(error=404, ui_message=gettext("page_not_found"))

        return render_template("teacher-manual.html",
                               current_page="teacher-manual",
                               javascript_page_options=dict(page='teacher-manual'),
                               page_title=page_title,
                               sections=sections)

    @route("/manual/<section_key>", methods=["GET"])
    def get_teacher_manual_section(self, section_key):
        """Send the links to what used to be a page per section to their place on the manual.

        The anchors carry the English keys the old pages were addressed by, so a link that
        was handed out before the manual became one page lands on the same text. A key we
        do not recognise -- a translated one, from a browser that kept it -- simply opens
        the manual at the top.
        """
        anchor = f'#manual-{section_key}' if re.fullmatch(r'[A-Za-z0-9_-]+', section_key) else ''
        return redirect(f'/for-teachers/manual{anchor}')

    @route("/class/all", methods=["GET"])
    @requires_teacher
    def get_classes(self, user):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        class_customizations = self._get_class_customizations_map(teacher_classes)
        active_classes, archived_classes = self._split_teacher_classes_by_archive_state(teacher_classes)
        logger.info(teacher_classes)
        return render_template(
            "for-teachers/classes/classes.html",
            current_page="classes",
            page_title=gettext("classes"),
            active_classes=active_classes,
            archived_classes=archived_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
            javascript_page_options=dict(
                page="classes",
            ),
        )

    @staticmethod
    def _split_teacher_classes_by_archive_state(teacher_classes):
        active_classes = []
        archived_classes = []

        for _class in teacher_classes:
            _class["date"] = utils.localized_date_format(_class["date"], only_date=True)
            if _class.get("archived"):
                archived_classes.append(_class)
            else:
                active_classes.append(_class)

        return active_classes, archived_classes

    def _get_class_customizations_map(self, teacher_classes):
        class_customizations = [
            self.db.get_class_customizations(_class["id"])
            for _class in teacher_classes
        ]
        return {
            customizations["id"]: customizations
            for customizations in class_customizations
            if customizations and "id" in customizations
        }

    def _get_teacher_classes_after_class_update(
        self,
        username,
        class_id,
        *,
        expected_archived=None,
        should_exist=True,
        max_retries=5,
        retry_delay_s=0.1,
    ):
        """Fetch teacher classes and retry briefly until a class mutation is visible.

        Class lists are queried through an index and can be eventually consistent.
        Retrying here prevents HTMX responses from lagging one action behind.
        """
        teacher_classes = []

        for attempt in range(max_retries + 1):
            teacher_classes = self.db.get_teacher_classes(username, True)
            matching_class = next((c for c in teacher_classes if c.get("id") == class_id), None)

            if should_exist is False and matching_class is None:
                return teacher_classes

            if should_exist is True and matching_class is not None:
                if expected_archived is None:
                    return teacher_classes
                if bool(matching_class.get("archived", False)) == expected_archived:
                    return teacher_classes

            if attempt < max_retries:
                time.sleep(retry_delay_s)

        return teacher_classes

    @route("/class/<class_id>", methods=["DELETE"])
    @requires_login
    def delete_class_redesign(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class:
            return make_response(gettext("no_such_class"), 404)
        if Class["teacher"] != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        self.db.delete_class(Class)
        teacher_classes = self._get_teacher_classes_after_class_update(
            user["username"],
            class_id,
            should_exist=False,
        )
        active_classes, archived_classes = self._split_teacher_classes_by_archive_state(teacher_classes)
        class_customizations = self._get_class_customizations_map(teacher_classes)

        return render_partial(
            "for-teachers/classes/htmx-classes-sections.html",
            active_classes=active_classes,
            archived_classes=archived_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
        )

    @route("/class/<class_id>/archive", methods=["POST"])
    @requires_login
    def archive_class_redesign(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class:
            return make_response(gettext("no_such_class"), 404)
        if Class["teacher"] != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        self.db.update_class_data(class_id, {"archived": True})
        teacher_classes = self._get_teacher_classes_after_class_update(
            user["username"],
            class_id,
            expected_archived=True,
            should_exist=True,
        )
        active_classes, archived_classes = self._split_teacher_classes_by_archive_state(teacher_classes)
        class_customizations = self._get_class_customizations_map(teacher_classes)

        return render_partial(
            "for-teachers/classes/htmx-classes-sections.html",
            active_classes=active_classes,
            archived_classes=archived_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
        )

    @route("/class/<class_id>/unarchive", methods=["POST"])
    @requires_login
    def unarchive_class_redesign(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class:
            return make_response(gettext("no_such_class"), 404)
        if Class["teacher"] != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        self.db.update_class_data(class_id, {"archived": False})
        teacher_classes = self._get_teacher_classes_after_class_update(
            user["username"],
            class_id,
            expected_archived=False,
            should_exist=True,
        )
        active_classes, archived_classes = self._split_teacher_classes_by_archive_state(teacher_classes)
        class_customizations = self._get_class_customizations_map(teacher_classes)

        return render_partial(
            "for-teachers/classes/htmx-classes-sections.html",
            active_classes=active_classes,
            archived_classes=archived_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
        )

    @route("/class/new", methods=["GET"])
    @requires_teacher
    def new_class(self, user):
        if not is_teacher(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        return render_template(
            "for-teachers/classes/new-class.html",
            current_page="new_page",
            page_title=gettext("new_class_page"),
            teacher_classes=teacher_classes,
            javascript_page_options=dict(
                page='new-class'
            ))

    @route("/class/<class_id>", methods=["GET"])
    @requires_login
    def get_class_redesign(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        session['class_id'] = class_id

        return render_template(
            "for-teachers/classes/view-class.html",
            current_page="view-class",
            # TODO: maybe change this title
            page_title=gettext("title_class-overview"),
            _class=Class,
            javascript_page_options=dict(
                page="view-class"
            )
        )

    @route("/class/<class_id>/graph", methods=["GET"])
    @requires_login
    def get_class_graph(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        session['class_id'] = class_id
        #        students = Class.get("students", [])
        graph_students = []
        level = request.args.get("level", 1, type=int)
        # TODO esta funcion luego la voy a romper en partes, por ejemplo la parte de
        # calcular el grafico de los estudiantes deberia ir aqui
        _, _, _, _, _, graph_students, _ = self.get_grid_info(user, class_id, level)
        return render_template(
            "for-teachers/classes/performance-graph.html",
            current_page="performance-graph",
            page_title=gettext("title_performance_graph"),
            _class=Class,
            javascript_page_options=dict(
                page="performance-graph",
            ),
            graph_options=dict(
                level=level,
                graph_students=graph_students,
            )
        )

    @route("/class/<class_id>/grade", methods=["GET"])
    @requires_login
    def get_grading_page(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        filters, sort_orders, page = self.grading_table_request()
        page_of_adventures, pagination = self.grading_table_rows(
            Class, user, filters, sort_orders, page
        )
        session["class_id"] = class_id
        customizations = get_customizations(self.db, Class["id"])
        adventures_per_level = hedy_website_utils.load_all_adventures_for_index(
            customizations=customizations,
            user_programs={},
            all_languages_adventures=ADVENTURES,
        )
        adventure_list = hedy_website_utils.unique_adventures_list(adventures_per_level)
        return render_template(
            "for-teachers/classes/grade-class.html",
            current_page="grade-class",
            page_title=gettext("title_grade_class"),
            class_info=Class,
            students=sorted(Class.get("students", [])),
            adventures=adventure_list,
            student_adventures=page_of_adventures,
            pagination=self.with_pager_urls(class_id, pagination, filters, sort_orders),
            filters=filters,
            sort_orders=sort_orders,
            javascript_page_options=dict(
                page="grade-class",
            ),
        )

    def build_student_adventures(self, Class, user, levels, with_ticked=True):
        """
        Builds the student adventures dictionary for grading.
        Args:
            Class: The class object
            user: The teacher looking at the page
            levels: List of levels to include
            with_ticked: whether to read which of these have been ticked off. Reading them
                costs a request per hundred rows, so a caller that only shows a page of the
                rows is better off leaving this out and calling `fill_ticked_state` on the
                page it ends up showing.
        Returns:
            student_adventures: dict
        """
        students, class_adventures_formatted, adventure_names = (
            self.get_class_information(Class, user)
        )

        # Collect the rows first and look up their ticked state in one go afterwards. A class
        # can easily have hundreds of submitted programs, and reading them one at a time is a
        # round trip per row.
        rows = []
        for student in students:
            all_programs = self.db.last_programs_for_user_all_levels(student)
            for level in levels:
                programs = all_programs.get(level, {})
                for _, program in programs.items():
                    if "adventure_name" not in program:
                        continue
                    if not program.get("submitted", False):
                        continue
                    name = adventure_names.get(
                        program["adventure_name"], program["adventure_name"]
                    )
                    customized_level = class_adventures_formatted.get(
                        str(program["level"])
                    )
                    if next(
                        (
                            adventure
                            for adventure in customized_level
                            if adventure["name"] == name
                        ),
                        False,
                    ):
                        student_adventure_id = (
                            f"{student}-{program['adventure_name']}-{level}"
                        )
                        rows.append((student_adventure_id, student, name, program))

        ticked_adventures = (
            self.db.student_adventures_by_ids([row[0] for row in rows]) if with_ticked else {}
        )

        student_adventures = {}
        for student_adventure_id, student, name, program in rows:
            # A row without a record has never been ticked. One is written when a teacher
            # actually ticks the box, so that looking at this page does not write to the
            # database once per program shown.
            current_adventure = ticked_adventures.get(student_adventure_id)
            student_adventures[student_adventure_id] = dict(
                level=str(program["level"]),
                name=name,
                program_id=program["id"],
                code=program["code"],
                student=student,
                adventure_name=program["adventure_name"],
                ticked=current_adventure["ticked"] if current_adventure else False,
                is_modified=program.get("is_modified"),
                timestamp=program["date"],
                date=utils.localized_date_format(
                    program["date"], only_date=True
                ),
            )
        return student_adventures

    @staticmethod
    def grading_table_request():
        """Read the filter, the sort and the page the request asks for.

        The page route and the htmx route both take the same parameters, so that the URL a
        pager pushes is a page that can be opened, reloaded and gone back to.
        """
        filters = dict(
            filter_level=request.args.get("filter_level", "all", type=str),
            filter_student=request.args.get("filter_student", "all", type=str),
            filter_adventure=request.args.get("filter_adventure", "all", type=str),
        )
        sort_orders = {}
        for column in ("level", "student", "name", "timestamp", "ticked"):
            if request.args.get(column, "none") != "none":
                sort_orders[column] = request.args[column] == "ascendent"
        return filters, sort_orders, request.args.get("page", 1, type=int)

    def grading_table_rows(self, Class, user, filters, sort_orders, page):
        """Build, filter, sort and then page the rows of the grading table."""
        if filters["filter_level"] == "all":
            levels = list(range(1, hedy.HEDY_MAX_LEVEL + 1))
        else:
            try:
                levels = [int(filters["filter_level"])]
            except ValueError:
                levels = [1]

        # Which rows have been ticked is read separately, because a class can have many
        # hundreds of them and only a page of them is ever shown. Reading all of them is a
        # request per hundred rows against a table that will throttle long before that is
        # free.
        sorting_on_ticked = "ticked" in sort_orders

        student_adventures = self.build_student_adventures(
            Class, user, levels, with_ticked=sorting_on_ticked
        )
        student_adventures = self.filter_student_adventures(
            student_adventures, filters["filter_student"], filters["filter_adventure"]
        )
        student_adventures = self.sort_student_adventures(student_adventures, sort_orders)
        # Paging comes last, so that filtering and sorting still see every row and the pager
        # tells the truth about what it is paging through.
        page_of_adventures, pagination = self.paginate_student_adventures(
            student_adventures, page
        )
        if not sorting_on_ticked:
            page_of_adventures = self.fill_ticked_state(page_of_adventures)
        return page_of_adventures, pagination

    def fill_ticked_state(self, student_adventures: dict):
        """Read which of these rows have been ticked off, and say so on them.

        A row with no record has never been ticked: one is written when a teacher actually
        ticks the box.
        """
        ticked_adventures = self.db.student_adventures_by_ids(list(student_adventures))
        return {
            student_adventure_id: dict(
                row,
                ticked=bool(ticked_adventures.get(student_adventure_id, {}).get("ticked")),
            )
            for student_adventure_id, row in student_adventures.items()
        }

    # How many pages are listed on either side of the one being looked at, before the list
    # is broken by an ellipsis. First and last are always listed.
    PAGER_WINDOW = 2

    @classmethod
    def pager_page_numbers(cls, page, pages):
        """The page numbers to offer, with None where the list is broken by an ellipsis.

        A class with hundreds of submitted programs runs to dozens of pages, and listing
        every one of them would be its own wall of buttons.
        """
        if pages <= 2 * cls.PAGER_WINDOW + 3:
            return list(range(1, pages + 1))

        shown = {1, pages}
        shown.update(range(max(1, page - cls.PAGER_WINDOW), min(pages, page + cls.PAGER_WINDOW) + 1))

        numbers = []
        previous = 0
        for number in sorted(shown):
            # A gap of exactly one page is not worth an ellipsis: it is the same width.
            if number - previous == 2:
                numbers.append(previous + 1)
            elif number - previous > 2:
                numbers.append(None)
            numbers.append(number)
            previous = number
        return numbers

    def with_pager_urls(self, class_id, pagination, filters, sort_orders):
        """Add everything the pager needs to a pagination dict.

        Every page gets two addresses: the page to put in the browser's history, and the
        htmx endpoint that fills the table. Both carry the filter and the sort, so a page
        opened straight from the history pages on with the same ones.
        """
        def query(page):
            parameters = dict(filters, page=page)
            parameters.update({
                column: "ascendent" if ascending else "descendent"
                for column, ascending in sort_orders.items()
            })
            return parameters

        def page_link(page):
            if page is None:
                return None
            return dict(
                page=page,
                current=page == pagination["page"],
                url=url_for("teachers.get_grading_page", class_id=class_id, **query(page)),
                rows_url=url_for(
                    "teachers.filter_sort_grading_page", class_id=class_id, **query(page)
                ),
            )

        return dict(
            pagination,
            numbers=[
                page_link(number)
                for number in self.pager_page_numbers(pagination["page"], pagination["pages"])
            ],
        )

    def paginate_student_adventures(self, student_adventures: dict, page: int):
        """Return one page of the grading table, and what a pager needs to describe it.

        A class of twenty students can have many hundreds of submitted programs, and every
        row costs the browser markup, a fold handler and a checkbox to wire up. Sorting and
        filtering have to see the whole set, so this runs last.

        Args:
            student_adventures: dict mapping id -> program dict, already filtered and sorted
            page: the page to return, counting from 1
        Returns:
            (dict of this page's student_adventures, dict describing the page)
        """
        total = len(student_adventures)
        pages = max(1, math.ceil(total / GRADING_PAGE_SIZE))
        page = min(max(page, 1), pages)
        start = (page - 1) * GRADING_PAGE_SIZE

        rows = list(student_adventures.items())[start:start + GRADING_PAGE_SIZE]
        pagination = dict(
            page=page,
            pages=pages,
            total=total,
            # Counting from 1, and 0 of 0 rather than 1 of 0 when there is nothing to show.
            first=start + 1 if rows else 0,
            last=start + len(rows),
            has_previous=page > 1,
            has_next=page < pages,
        )
        return dict(rows), pagination

    def filter_student_adventures(self, student_adventures: dict, filter_student: str, filter_adventure: str):
        """
        Return a subset of student_adventures filtered by student and adventure.
        Args:
            student_adventures: dict mapping id -> program dict
            filter_student: student username or "all"
            filter_adventure: adventure id or "all"
        Returns:
            dict of filtered student_adventures
        """
        return {
            student_adventure_id: prog
            for student_adventure_id, prog in student_adventures.items()
            if (filter_student == "all" or prog.get("student") == filter_student)
            and (filter_adventure == "all" or prog.get("adventure_name") == filter_adventure)
        }

    def sort_student_adventures(self, student_adventures: dict, sort_orders: dict):
        """
        Return a sorted version of student_adventures based on sort_orders.
        Args:
            student_adventures: dict mapping id -> program dict
            sort_orders: dict mapping column name to bool (True for ascendent, False for descendent)
        Returns:
            dict of sorted student_adventures
        """
        def cmp_items(a, b):
            _, va = a
            _, vb = b
            for col, asc in sort_orders.items():
                va_val = va[col]
                vb_val = vb[col]
                if isinstance(va_val, str) and isinstance(vb_val, str):
                    # For strings, use case-insensitive comparison
                    va_val = va_val.lower()
                    vb_val = vb_val.lower()
                # For descending, swap comparison
                if not asc:
                    va_val, vb_val = vb_val, va_val
                if va_val < vb_val:
                    return -1
                elif va_val > vb_val:
                    return 1
            return 0

        # Sort by each column in reverse order (last column first)
        sorted_adventures = sorted(student_adventures.items(), key=functools.cmp_to_key(cmp_items))
        return dict(sorted_adventures)

    @staticmethod
    def _normalize_manage_class_sort_timestamp(timestamp):
        if timestamp is None:
            return float("-inf")
        if isinstance(timestamp, datetime):
            return timestamp.timestamp()
        try:
            normalized_timestamp = int(timestamp)
        except (TypeError, ValueError):
            return float("-inf")
        if normalized_timestamp > 10_000_000_000:
            return normalized_timestamp / 1000
        return normalized_timestamp

    def _build_manage_class_rows(self, Class):
        student_information = []

        for student_username in Class.get("students", []):
            student_info = self.db.user_by_username(student_username)
            if not student_info:
                continue

            last_login = student_info.get("last_login")
            normalized_student = dict(student_info)
            normalized_student["is_invite"] = False
            normalized_student["_sort_name"] = (normalized_student.get("username") or "").lower()
            normalized_student["_sort_timestamp"] = self._normalize_manage_class_sort_timestamp(last_login)
            normalized_student["last_login"] = (
                utils.localized_date_format(last_login)
                if last_login is not None
                else gettext("never")
            )
            student_information.append(normalized_student)

        invites = self.db.get_class_invites(class_id=Class["id"])
        for invite in invites:
            if invite.get("invited_as") != "student":
                continue
            normalized_invite = dict(invite)
            normalized_invite["is_invite"] = True
            normalized_invite["_sort_name"] = (normalized_invite.get("username") or "").lower()
            normalized_invite["_sort_timestamp"] = self._normalize_manage_class_sort_timestamp(
                normalized_invite.get("unformatted_timestamp")
            )
            normalized_invite["last_login"] = normalized_invite.get("timestamp") or gettext("never")
            student_information.append(normalized_invite)

        return student_information

    def _sort_manage_class_rows(self, student_information, student_order, timestamp_order):
        sort_instructions = []
        if timestamp_order in ["ascendent", "descendent"]:
            sort_instructions.append(("timestamp", timestamp_order == "descendent"))
        if student_order in ["ascendent", "descendent"]:
            sort_instructions.append(("student", student_order == "descendent"))

        for sort_field, reverse in sort_instructions:
            if sort_field == "timestamp":
                student_information.sort(
                    key=lambda item: item.get("_sort_timestamp", float("-inf")),
                    reverse=reverse,
                )
            else:
                student_information.sort(
                    key=lambda item: item.get("_sort_name", ""),
                    reverse=reverse,
                )

        return student_information

    @route("/class/<class_id>/grade/filter_sort", methods=["GET"])
    @requires_login
    def filter_sort_grading_page(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        filters, sort_orders, page = self.grading_table_request()
        page_of_adventures, pagination = self.grading_table_rows(
            Class, user, filters, sort_orders, page
        )

        return render_partial(
            "for-teachers/classes/htmx-grade-class-table-body.html",
            class_id=class_id,
            class_info=Class,
            students=sorted(Class.get("students", [])),
            student_adventures=page_of_adventures,
            pagination=self.with_pager_urls(class_id, pagination, filters, sort_orders),
            sort_orders=sort_orders
        )

    @route("/class/<class_id>/configure", methods=["GET"])
    @requires_login
    def configure_class(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        # Classes that were never customized have no record yet. Create one, otherwise this page
        # would draw every level as closed and the first toggle would have nothing to update.
        customizations = get_customizations(self.db, class_id)

        second_teacher_invites = [
            invite
            for invite in self.db.get_class_invites(class_id=class_id)
            if invite.get("invited_as") == "second_teacher"
        ]

        return render_template(
            "for-teachers/classes/configure-class.html",
            class_id=class_id,
            class_info=Class,
            customizations=customizations,
            second_teacher_invites=second_teacher_invites,
            max_level=hedy.HEDY_MAX_LEVEL,
            javascript_page_options=dict(
                page="configure-class",
            ),
        )

    @route("/customize-levels/<class_id>", methods=["POST"])
    @requires_teacher
    def update_class_customization_level(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        body = request.json
        # Validations
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)

        customizations = get_customizations(self.db, class_id)

        if "level" in body:
            # One level was toggled. Only touching that level means two teachers working on
            # the same class at the same time can no longer overwrite each other's levels.
            try:
                level = int(body["level"])
            except (TypeError, ValueError):
                return make_response(gettext("request_invalid"), 400)
            if level < 1 or level > hedy.HEDY_MAX_LEVEL:
                return make_response(gettext("request_invalid"), 400)
            _set_level_availability(customizations, level, bool(body.get("enabled")))
        elif isinstance(body.get("levels"), list):
            # The whole set of levels at once, as sent by older (cached) front-ends.
            try:
                levels = {int(i) for i in body["levels"]}
            except (TypeError, ValueError):
                return make_response(gettext("request_invalid"), 400)
            newly_opened = levels - set(customizations.get("levels", []))
            customizations["levels"] = sorted(levels)
            for level in newly_opened:
                _clear_opening_date(customizations, level)
        else:
            return make_response(gettext("request_invalid"), 400)

        customizations["updated_by"] = user["username"]
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user["email"])
        response = {"success": gettext("class_customize_success")}

        return make_response(response, 200)

    @route("/class/<class_id>/customize-level/<level>", methods=["GET"])
    @requires_login
    def customize_level(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return utils.error_page(error=404, ui_message=gettext("no_such_level"))
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return utils.error_page(error=404, ui_message=gettext("no_such_level"))

        session["class_id"] = class_id
        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )
        return render_template(
            "for-teachers/classes/customize-level.html",
            class_id=class_id,
            class_info=Class,
            level=level,
            customizations=customizations,
            adventures=adventures,
            available_adventures=available_adventures,
            javascript_page_options=dict(
                page="customize-level",
            ),
        )

    def _get_teacher_adventures_for_class(self, user, class_id):
        """Return own + second-teacher adventures for a class."""
        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures(
            [self.db.get_class(class_id)], user["username"]
        )
        return teacher_adventures + second_teacher_adventures

    def _render_customize_level_adventures_partial(self, class_id, level, adventures, available_adventures):
        """Render only the single-level sortable block used by HTMX updates."""
        return render_partial(
            "for-teachers/classes/htmx-customize-level-adventures.html",
            class_id=class_id,
            level=level,
            adventures=adventures[level],
            available_adventures=available_adventures[level],
        )

    @route("/class/<class_id>/customize-level/<level>/availability", methods=["POST"])
    @requires_login
    def update_customize_level_availability(self, user, class_id, level):
        """Enable or disable one level for a class and return refreshed availability UI."""
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        enabled_raw = str(request.form.get("enabled", "false")).strip().lower()
        enabled = enabled_raw in {"1", "true", "on", "yes"}

        customizations = get_customizations(self.db, class_id)
        _set_level_availability(customizations, level, enabled)
        customizations["updated_by"] = user["username"]
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user["email"])

        return render_partial(
            "for-teachers/classes/htmx-customize-level-availability-status.html",
            level=level,
            customizations=customizations,
        )

    @route("/class/<class_id>/customize-level/<level>/add-adventure", methods=["POST"])
    @requires_login
    def add_adventure_customize_level(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        adventure_ids = [
            adventure_id.strip()
            for adventure_id in request.form.getlist("adventure_id")
            if adventure_id and adventure_id.strip()
        ]
        if not adventure_ids:
            return make_response(gettext("request_invalid"), 400)

        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )
        teacher_adventures = self._get_teacher_adventures_for_class(user, class_id)
        teacher_adventure_ids = {adventure["id"] for adventure in teacher_adventures}

        level_key = str(level)
        added_any = False
        for adventure_id in adventure_ids:
            next_item = {
                "name": adventure_id,
                "from_teacher": adventure_id in teacher_adventure_ids,
            }
            if next_item not in customizations["sorted_adventures"][level_key]:
                customizations["sorted_adventures"][level_key].append(next_item)
                added_any = True

        if added_any:
            self.reorder_adventures(customizations["sorted_adventures"][level_key])
            self.db.update_class_customizations(customizations)
            add_class_customized_to_subscription(user["email"])

            customizations, adventures, _, available_adventures, _ = self.get_class_info(
                user, class_id, migrate_customizations=True
            )

        return self._render_customize_level_adventures_partial(
            class_id, level, adventures, available_adventures
        )

    @route("/class/<class_id>/customize-level/<level>/restore-default-adventures", methods=["POST"])
    @requires_login
    def restore_default_adventures_customize_level(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )

        level_key = str(level)
        customizations["sorted_adventures"][level_key] = [
            {"name": adventure_id, "from_teacher": False}
            for adventure_id in hedy_content.adventures_order_per_level().get(level, [])
        ]

        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user["email"])

        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )

        return self._render_customize_level_adventures_partial(
            class_id, level, adventures, available_adventures
        )

    @route("/class/<class_id>/customize-level/<level>/remove-adventure", methods=["POST"])
    @requires_login
    def remove_adventure_customize_level(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        adventure_id = request.args.get("adventure_id")
        if not adventure_id:
            return make_response(gettext("request_invalid"), 400)

        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )
        teacher_adventures = self._get_teacher_adventures_for_class(user, class_id)
        is_teacher_adventure = self.is_adventure_from_teacher(adventure_id, teacher_adventures)

        level_key = str(level)
        remove_item = {"name": adventure_id, "from_teacher": is_teacher_adventure}
        if remove_item in customizations["sorted_adventures"][level_key]:
            customizations["sorted_adventures"][level_key].remove(remove_item)
            self.db.update_class_customizations(customizations)
            add_class_customized_to_subscription(user["email"])

            customizations, adventures, _, available_adventures, _ = self.get_class_info(
                user, class_id, migrate_customizations=True
            )

        return self._render_customize_level_adventures_partial(
            class_id, level, adventures, available_adventures
        )

    @route("/class/<class_id>/customize-level/<level>/sort-adventures", methods=["POST"])
    @requires_login
    def sort_adventures_customize_level(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        adventures_from_request = request.form.getlist("adventure")
        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )
        teacher_adventures = self._get_teacher_adventures_for_class(user, class_id)

        level_key = str(level)
        customizations["sorted_adventures"][level_key] = []
        for adventure_id in adventures_from_request:
            is_teacher_adventure = self.is_adventure_from_teacher(adventure_id, teacher_adventures)
            customizations["sorted_adventures"][level_key].append(
                {"name": adventure_id, "from_teacher": is_teacher_adventure}
            )

        self.reorder_adventures(customizations["sorted_adventures"][level_key])
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user["email"])

        customizations, adventures, _, available_adventures, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )
        return self._render_customize_level_adventures_partial(
            class_id, level, adventures, available_adventures
        )

    @route("/class/<class_id>/customize-level/<level>/remove-all-adventures-modal", methods=["GET"])
    @requires_login
    def get_remove_all_adventures_customize_level_modal(self, user, class_id, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        try:
            level = int(level)
        except (TypeError, ValueError):
            return make_response(gettext("request_invalid"), 400)
        if level < 1 or level > hedy.HEDY_MAX_LEVEL:
            return make_response(gettext("request_invalid"), 400)

        modal_text = gettext("remove_customizations_prompt")
        htmx_endpoint = f"/for-teachers/class/{class_id}/customize-level/{level}/sort-adventures"
        htmx_target = "#level_adventures_panel"
        htmx_swap = "outerHTML"
        htmx_indicator = "#level_adventures_indicator"

        return render_partial(
            "modal/htmx-modal-confirm.html",
            modal_text=modal_text,
            htmx_endpoint=htmx_endpoint,
            htmx_target=htmx_target,
            htmx_swap=htmx_swap,
            htmx_indicator=htmx_indicator,
            modal_variant="redesign",
        )

    @route("/class/<class_id>/manage", methods=["GET"])
    @requires_login
    def manage_class(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        student_information = self._build_manage_class_rows(Class)
        return render_template(
            "for-teachers/classes/manage-class.html",
            class_id=class_id,
            class_info=Class,
            students=student_information,
            javascript_page_options=dict(
                page="manage-students",
            ),
        )

    @route("/class/<class_id>/manage/filter_sort", methods=["GET"])
    @requires_login
    def sort_management_page(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        student_order = request.args.get("student")
        timestamp_order = request.args.get("timestamp")
        student_information = self._build_manage_class_rows(Class)
        student_information = self._sort_manage_class_rows(
            student_information,
            student_order,
            timestamp_order,
        )

        return render_partial(
            "for-teachers/classes/manage-class-table-body.html",
            class_info=Class,
            students=student_information,
        )

    @route("/class/<class_id>/manage/invite", methods=["POST"])
    @requires_teacher
    def invite_users(self, user, class_id):
        if not isinstance(request.form.getlist('usernames'), list):
            return make_response(gettext("username_invalid"), 400)
        if len(request.form.getlist('usernames')) < 1:
            return make_response(gettext("username_empty"), 400)
        usernames = request.form.getlist('usernames')
        invite_as = 'student'
        Class = self.db.get_class(class_id)

        if not Class or not (utils.can_edit_class(user, Class)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        users = self.db.users_by_username(usernames)
        existing_students = set(Class.get("students", []))
        existing_invites = {
            invite.get("username")
            for invite in self.db.get_class_invites(class_id=class_id)
            if invite.get("invited_as") == "student"
        }

        for user in users:
            username = user.get("username")
            if not username:
                continue
            if username in existing_students or username in existing_invites:
                continue
            self.db.add_class_invite(
                username=username,
                class_id=class_id,
                invited_as=invite_as,
                invited_as_text=gettext(invite_as)
            )
        student_information = self._build_manage_class_rows(Class)
        return render_partial(
            "for-teachers/classes/manage-class-table-body.html",
            class_info=Class,
            students=student_information,
        )

    @route("/class/<class_id>/configure/invite", methods=["POST"])
    @requires_teacher
    def invite_second_teachers_configure(self, user, class_id):
        if not isinstance(request.form.getlist('usernames'), list):
            return make_response(gettext("username_invalid"), 400)
        if len(request.form.getlist('usernames')) < 1:
            return make_response(gettext("username_empty"), 400)

        usernames = request.form.getlist('usernames')
        Class = self.db.get_class(class_id)
        if not Class or not (utils.can_edit_class(user, Class)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        users = self.db.users_by_username(usernames)
        existing_invites = {
            invite.get("username")
            for invite in self.db.get_class_invites(class_id=class_id)
            if invite.get("invited_as") == "second_teacher"
        }
        existing_second_teachers = {
            teacher.get("username")
            for teacher in Class.get("second_teachers", [])
        }

        for invited_user in users:
            username = invited_user.get("username")
            if not username:
                continue
            if username == Class.get("teacher"):
                continue
            if username in existing_second_teachers or username in existing_invites:
                continue
            self.db.add_class_invite(
                username=username,
                class_id=class_id,
                invited_as="second_teacher",
                invited_as_text=gettext("second_teacher")
            )

        second_teacher_invites = [
            invite
            for invite in self.db.get_class_invites(class_id=Class["id"])
            if invite.get("invited_as") == "second_teacher"
        ]
        return render_partial(
            "for-teachers/classes/configure-class-teachers-table-body.html",
            class_info=Class,
            second_teacher_invites=second_teacher_invites,
        )

    @route("/program/<class_id>/grade", methods=["POST"])
    @requires_login
    def tick_student_adventure(self, user, class_id):
        level = request.args.get("level")
        student_name = request.args.get("student", type=str)
        adventure_name = request.args.get("adventure_name", type=str)
        program_id = request.args.get("program_id", type=str)
        student_adventure_id = f"{student_name}-{adventure_name}-{level}"
        student_adventure = self.db.student_adventure_by_id(student_adventure_id)
        if student_adventure:
            student_adventure = self.db.update_student_adventure(
                student_adventure_id, student_adventure["ticked"]
            )
        elif program_id:
            # Looking at the grading page no longer writes a record per program shown, so
            # the first tick of a box is what creates one.
            student_adventure = self.db.store_student_adventure(
                dict(id=student_adventure_id, ticked=True, program_id=program_id)
            )
        else:
            return utils.error_page(error=404, ui_message=gettext("no_programs"))
        return jinja_partials.render_partial(
            "for-teachers/classes/htmx-grade-class-checkbox.html",
            is_ticked=student_adventure["ticked"],
            student=student_name,
            adventure_name=adventure_name,
            program_id=student_adventure.get("program_id", program_id),
            level=level,
            class_id=class_id
        )

    def get_class_information(self, Class, user):
        # First we get the class information, like students adentures and customizations
        students = Class.get("students", [])
        if hedy_content.Adventures(g.lang).has_adventures():
            adventures = hedy_content.Adventures(g.lang).get_adventure_keyname_name_levels()
        else:
            adventures = hedy_content.Adventures("en").get_adventure_keyname_name_levels()

        students = sorted(Class.get("students", []))
        teacher_adventures = self.db.get_teacher_adventures(user["username"])

        class_info = get_customizations(self.db, Class["id"])
        class_adventures = class_info.get('sorted_adventures')

        adventure_names = {}
        for adv_key, adv_dic in adventures.items():
            for name, _ in adv_dic.items():
                adventure_names[adv_key] = hedy_content.get_localized_name(name, g.keyword_lang)

        for adventure in teacher_adventures:
            adventure_names[adventure['id']] = adventure['name']

        class_adventures_formatted = {}
        for key, value in class_adventures.items():
            adventure_list = []
            for adventure in value:
                # if the adventure is not in adventure names it means that the data in the customizations is bad
                if not adventure['name'] == 'next' and adventure['name'] in adventure_names:
                    adventure_list.append({'name': adventure_names[adventure['name']], 'id': adventure['name']})
            class_adventures_formatted[key] = adventure_list
        return students, class_adventures_formatted, adventure_names

    @route("/legacy/class/<class_id>", methods=["GET"])
    @requires_login
    def get_class_legacy(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        session['class_id'] = class_id

        students = Class.get("students", [])
        invites = self.db.get_class_invites(class_id=class_id)
        level = Class.get('last_viewed_level', 1)
        student_overview_table, _, class_adventures_formatted, \
            _, student_adventures, graph_students, students_info = self.get_grid_info(user, class_id, level)

        teacher = user if Class["teacher"] == user["username"] else self.db.user_by_username(Class["teacher"])
        second_teachers = [teacher] + Class.get("second_teachers", [])

        if utils.is_testing_request(request):
            return make_response({
                "students": graph_students,
                # TODO: remove once we deploy new redesign
                "link": Class["link"],
                "name": Class["name"],
                "id": Class["id"]
            }, 200)

        return render_template(
            "class-overview.html",
            current_page="for-teachers",
            page_title=gettext("title_class-overview"),
            invites=invites,
            level=level,
            class_info={
                "students": len(students),
                # TODO: remove once we deploy new redesign
                "link": os.getenv("BASE_URL", "") + "/hedy/l/" + Class["link"],
                "teacher": Class["teacher"],
                "second_teachers": second_teachers,
                "name": Class["name"],
                "id": Class["id"],
            },
            javascript_page_options=dict(
                page="class-overview"
            ),
            adventure_table={
                'students': student_overview_table,
                'adventures': class_adventures_formatted,
                'student_adventures': student_adventures,
                'graph_options': {
                    'level': level,
                    'graph_students': graph_students
                }
            },
            students_info=students_info
        )

    def get_grid_info(self, user, class_id, level):
        class_ = self.db.get_class(class_id)
        if hedy_content.Adventures(g.lang).has_adventures():
            adventures = hedy_content.Adventures(g.lang).get_adventure_keyname_name_levels()
        else:
            adventures = hedy_content.Adventures("en").get_adventure_keyname_name_levels()

        students = sorted(class_.get("students", []))
        teacher_adventures = self.db.get_teacher_adventures(user["username"])

        class_info = get_customizations(self.db, class_id)
        class_adventures = class_info.get('sorted_adventures')

        adventure_names = {}
        for adv_key, adv_dic in adventures.items():
            for name, _ in adv_dic.items():
                adventure_names[adv_key] = hedy_content.get_localized_name(name, g.keyword_lang)

        for adventure in teacher_adventures:
            adventure_names[adventure['id']] = adventure['name']

        class_adventures_formatted = {}
        for key, value in class_adventures.items():
            adventure_list = []
            for adventure in value:
                # if the adventure is not in adventure names it means that the data in the customizations is bad
                if not adventure['name'] == 'next' and adventure['name'] in adventure_names:
                    adventure_list.append({'name': adventure_names[adventure['name']], 'id': adventure['name']})
            class_adventures_formatted[key] = adventure_list

        student_adventures = {}
        graph_students = []

        students_info = {}
        for student_username in students:
            student = self.db.user_by_username(student_username)
            # Fixme: The get_quiz_stats function requires a list of ids -> doesn't work on single string
            quiz_scores = self.db.get_quiz_stats([student_username])
            # Verify if the user did finish any quiz before getting the max() of the finished levels
            finished_quizzes = any("finished" in x for x in quiz_scores)
            highest_quiz = max([x.get("level") for x in quiz_scores if x.get("finished")]) if finished_quizzes else "-"
            students_info[student_username] = {
                "last_login": student["last_login"],
                "highest_level": highest_quiz,
                "adventures_ticked": 0
            }

        for student, info in students_info.items():
            info["last_login"] = utils.localized_date_format(info.get("last_login", 0))

        for student in students:
            programs = self.db.last_level_programs_for_user(student, level)
            program_stats = self.db.get_program_stats_per_level(student, level)
            adventures_tried = 0
            number_of_errors = 0
            successful_runs = 0
            # We use the program stats to get the number of errors, and successful runs in this level
            for stat in program_stats:
                successful_runs += stat.get('successful_runs', 0)
                for key in stat:
                    if "Exception" in key:
                        number_of_errors += stat[key]

            # and we use the stored programs to get the numbers of adventures tried by the student
            # and also to populate the table
            for _, program in programs.items():
                # Old programs sometimes don't have adventures associated to them
                # So skip them
                if 'adventure_name' not in program:
                    continue

                if str(program['level']) not in class_adventures_formatted:
                    continue
                adventures_tried += 1
                name = adventure_names.get(program['adventure_name'], program['adventure_name'])
                customized_level = class_adventures_formatted.get(str(program['level']))
                if next((adventure for adventure in customized_level if adventure["name"] == name), False)\
                        and program.get('is_modified'):
                    student_adventure_id = f"{student}-{program['adventure_name']}-{level}"
                    current_adventure = self.db.student_adventure_by_id(student_adventure_id)
                    if not current_adventure:
                        # store the adventure in case it's not in the table
                        current_adventure = self.db.store_student_adventure(
                            dict(id=f"{student_adventure_id}", ticked=False, program_id=program['id']))

                    current_program = dict(level=str(program['level']), name=name,
                                           program=program['id'], ticked=current_adventure['ticked'])

                    if current_adventure['ticked']:
                        students_info[student]['adventures_ticked'] += 1

                    student_adventures[student_adventure_id] = current_program
            graph_students.append(
                {
                    "username": student,
                    "programs": len(programs),
                    "adventures_tried": adventures_tried,
                    "number_of_errors": number_of_errors,
                    "successful_runs": successful_runs
                }
            )
        return students, class_, class_adventures_formatted, adventure_names, \
            student_adventures, graph_students, students_info

    def is_program_modified(self, program, full_adventures, teacher_adventures):
        # a single adventure migh have several code snippets, formatted using markdown
        # we need to get them individually
        adventure_info = full_adventures.get(program['adventure_name'], {})\
            .get('levels', {})\
            .get(program['level'], {})

        example_codes = []
        # for what I can see the examples codes start with no index, and then jump to two
        # e.g: example_code, example_code_2, etc.
        example_codes.append(adventure_info.get('example_code', ''))
        i = 2
        while adventure_info.get(f'example_code_{i}') is not None:
            example_codes.append(adventure_info[f'example_code_{i}'])
            i += 1
        # Examples codes sometimes are not single code sections
        # but actually can be several code sections mixed with text
        # formatted using markdown.
        adventure_snippets = []
        for code in example_codes:
            consecutive_backticks = 0
            inside_code = False
            previous_char = ''
            code_start = -1
            for index, char in enumerate(code):
                if char == '`':
                    consecutive_backticks += 1
                    if consecutive_backticks == 3:
                        # We've already finished the code section, which means
                        # we can add it to the example_codes array
                        if inside_code:
                            adventure_snippets.append(code[code_start:index-3])
                            inside_code = False
                        # We are starting a code section, therefore we need to save this index
                        else:
                            code_start = index + 1
                            inside_code = True
                # if we find a char before 3 consecutive backticks it's either inline code
                # or a malformed code section
                elif char != '`' and previous_char == '`':
                    consecutive_backticks = 0
                previous_char = char
        # now we have to get the snippets of the teacher adventures
        for adventure in teacher_adventures:
            if program['adventure_name'] == adventure["id"]:
                content = adventure['content']
                soup = BeautifulSoup(content, features="html.parser")
                for pre in soup.find_all('pre'):
                    adventure_snippets.append(pre.text)

        student_code = program['code'].strip()
        # now we have to calculate the differences between the student code and the code snippets
        can_save = True
        for snippet in adventure_snippets:
            if re.search(r'<code.*?>.*?</code>', snippet):
                snippet = re.sub(r'<code.*?>(.*?)</code>', r'\1', snippet)
            snippet = snippet.strip()
            seq_match = SequenceMatcher(None, snippet, student_code)
            matching_ratio = round(seq_match.ratio(), 2)
            # Allowing a difference of more than 10% or the student filled the placeholders
            if matching_ratio >= 0.95 and (self.has_placeholder(student_code) or not self.has_placeholder(snippet)):
                can_save = False
        return can_save

    def has_placeholder(self, code):
        return re.search(r'(?<![^ \n])(_)(?= |$)', code, re.M) is not None

    @route("/check_adventure", methods=["POST"])
    @requires_login
    def check_adventure(self, user):
        level = request.args.get('level')
        student_name = request.args.get('student_name', type=str)
        adventure_name = request.args.get('adventure_name', type=str)
        program_id = request.args.get('program_id', type=str)
        student_adventure_id = f"{student_name}-{adventure_name}-{level}"
        current_adventure = self.db.student_adventure_by_id(student_adventure_id)
        if not current_adventure:
            # store the adventure in case it's not in the table
            current_adventure = self.db.store_student_adventure(
                dict(id=f"{student_adventure_id}", ticked=False, program_id=program_id))

        self.db.update_student_adventure(student_adventure_id, current_adventure['ticked'])

        return make_response({'message': 'success'})

    @route("/grid_overview/<class_id>/change_checkbox", methods=["POST"])
    @requires_login
    def change_checkbox(self, user, class_id):
        level = request.args.get("level")
        student_name = request.args.get("student", type=str)
        adventure_name = request.args.get("adventure", type=str)

        students, class_, class_adventures_formatted, adventure_names, _, _, _ = (
            self.get_grid_info(user, class_id, level)
        )

        adventure_names = {value: key for key, value in adventure_names.items()}
        student_adventure_id = f"{student_name}-{adventure_name}-{level}"
        current_adventure = self.db.student_adventure_by_id(student_adventure_id)
        if not current_adventure:
            return utils.error_page(error=404, ui_message=gettext("no_programs"))

        self.db.update_student_adventure(student_adventure_id, current_adventure["ticked"])
        (
            student_overview_table,
            class_,
            class_adventures_formatted,
            adventure_names,
            student_adventures,
            _,
            students_info,
        ) = self.get_grid_info(user, class_id, level)

        return jinja_partials.render_partial(
            "customize-grid/partial-grid-tables.html",
            level=level,
            class_info={
                "id": class_id,
                "students": students,
                "name": class_["name"],
                "link": class_["link"],
            },
            adventure_table={
                "students": student_overview_table,
                "adventures": class_adventures_formatted,
                "student_adventures": student_adventures,
                "level": level,
            },
            students_info=students_info,
        )

    @route("/class/<class_id>/remove_student_modal/<student_id>", methods=["GET"])
    @requires_teacher
    def get_remove_student_modal(self, user, class_id, student_id):
        level = request.args.get('level')
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        modal_text = gettext('remove_student_prompt')
        htmx_endpoint = f'/for-teachers/class/{class_id}/remove_student/{student_id}?level={level}'
        htmx_target = "#adventure_overview"
        hyperscript = "on htmx:afterRequest wait 150ms then hedyApp.initializeGraph()"

        return render_partial('modal/htmx-modal-confirm.html',
                              modal_text=modal_text,
                              htmx_endpoint=htmx_endpoint,
                              htmx_target=htmx_target,
                              hyperscript=hyperscript)

    @route("/class/<class_id>/manage/remove_student_modal/<student_id>", methods=["GET"])
    @requires_teacher
    def get_remove_student_modal_redesign(self, user, class_id, student_id):
        is_invite = request.args.get('is_invite', type=int)
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        modal_text_template = gettext('remove_student_prompt')
        try:
            modal_text = modal_text_template.format(student='', student_name='')
        except (KeyError, IndexError, ValueError):
            modal_text = modal_text_template
        # Usernames can contain spaces quote them instead of stripping whitespace
        htmx_endpoint = (f'/for-teachers/class/{class_id}/manage/remove_student/'
                         f'{quote(student_id, safe="")}?is_invite={is_invite}')
        htmx_target = "#students-table"
        hyperscript = ""
        htmx_success_message = gettext("student_removed_successfully")
        return render_partial(
            'modal/htmx-modal-confirm.html',
            modal_text=modal_text,
            htmx_endpoint=htmx_endpoint,
            htmx_target=htmx_target,
            hyperscript=hyperscript,
            htmx_success_message=htmx_success_message,
            confirm_button_label=gettext('remove'),
            confirm_button_class='red-btn-new',
            modal_title=gettext('remove'),
            modal_title_name=student_id,
            modal_variant='redesign'
        )

    @route(
        "/class/<class_id>/manage/remove_student/<student_id>",
        methods=["POST"],
    )
    @requires_login
    def remove_student_from_class_redesign(self, user, class_id, student_id):
        is_invite = bool(request.args.get("is_invite", type=int))
        Class = self.db.get_class(class_id)
        if not Class or not (utils.can_edit_class(user, Class)):
            return make_response(gettext("ajax_error"), 400)

        if is_invite:
            self.db.remove_user_class_invite(student_id, class_id)
        else:
            self.db.remove_student_from_class(Class["id"], student_id)

        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        student_information = self._build_manage_class_rows(Class)
        return jinja_partials.render_partial(
            "for-teachers/classes/manage-class-table.html",
            class_id=class_id,
            class_info=Class,
            students=student_information,
        )

    @route("/class/<class_id>/remove_student/<student_id>", methods=["POST"])
    @requires_login
    def leave_class(self, user, class_id, student_id):
        # We use the level to redraw the adventure table in the level
        # the teacher was using before
        level = request.args.get('level')
        Class = self.db.get_class(class_id)
        if not Class or not (utils.can_edit_class(user, Class)):
            return make_response(gettext("ajax_error"), 400)

        self.db.remove_student_from_class(Class["id"], student_id)
        students, class_, class_adventures_formatted, \
            adventure_names, student_adventures, graph_students, students_info = self.get_grid_info(
                user, class_id, level)

        return jinja_partials.render_partial("customize-grid/partial-grid-levels.html",
                                             level=level,
                                             class_info={"id": class_id, "students": students, "name": class_["name"]},
                                             max_level=hedy.HEDY_MAX_LEVEL,
                                             class_adventures=class_adventures_formatted,
                                             adventure_names=adventure_names,
                                             student_adventures=student_adventures,
                                             adventure_table={
                                                 'students': students,
                                                 'adventures': class_adventures_formatted,
                                                 'student_adventures': student_adventures,
                                                 'graph_options': {
                                                     'level': level,
                                                     'graph_students': graph_students
                                                 }
                                             },
                                             students_info=students_info
                                             )

    @route("/grid_overview/<class_id>/level", methods=["GET"])
    @requires_login
    def change_dropdown_level_class_overview(self, user, class_id):
        level = request.args.get('level')
        students, class_, class_adventures_formatted, \
            adventure_names, student_adventures, graph_students, students_info = self.get_grid_info(
                user, class_id, level)
        adventure_names = {value: key for key, value in adventure_names.items()}
        self.db.update_last_viewed_level_in_class(class_id, int(level))
        return jinja_partials.render_partial("customize-grid/partial-grid-levels.html",
                                             level=level,
                                             class_info={"id": class_id, "students": students, "name": class_["name"]},
                                             max_level=hedy.HEDY_MAX_LEVEL,
                                             class_adventures=class_adventures_formatted,
                                             adventure_names=adventure_names,
                                             student_adventures=student_adventures,
                                             adventure_table={
                                                 'students': students,
                                                 'adventures': class_adventures_formatted,
                                                 'student_adventures': student_adventures,
                                                 'graph_options': {
                                                     'level': level,
                                                     'graph_students': graph_students
                                                 }
                                             },
                                             students_info=students_info
                                             )

    @route("/get_student_programs", methods=["GET"])
    @requires_teacher
    def show_students_programs_performance_graph(self, user):
        """
        This function is used to show the programs of a severl students within the performance graph page
        """
        usernames = request.args.getlist('usernames')
        level = request.args.get('level', type=int)
        student = 'student1'  # TODO: remove
        programs_per_user = {}
        for username in usernames:
            programs_per_user[username] = self.db.level_programs_for_user(username, level)

        # Preparing the adventure names
        if hedy_content.Adventures(g.lang).has_adventures():
            adventures = hedy_content.Adventures(g.lang).get_adventure_keyname_name_levels()
        else:
            adventures = hedy_content.Adventures("en").get_adventure_keyname_name_levels()

        adventure_names = {}
        for adv_key, adv_dic in adventures.items():
            for name, _ in adv_dic.items():
                adventure_names[adv_key] = hedy_content.get_localized_name(name, g.keyword_lang)

        teacher_adventures = self.db.get_teacher_adventures(user["username"])
        for adventure in teacher_adventures:
            adventure_names[adventure['id']] = adventure['name']
        # Now that we have the adventure names, we can start processing the programs
        programs = {username: [] for username in usernames}
        for username, result in programs_per_user.items():
            for item in result:
                date = utils.delta_timestamp(item['date'])
                # This way we only keep the first 4 lines to show as preview to the user
                preview_code = "\n".join(item['code'].split("\n")[:4])
                if item.get('is_modified', True):
                    programs[username].append(
                        {'id': item['id'],
                         'preview_code': preview_code,
                         'code': item['code'],
                         'date': date,
                         'level': item['level'],
                         'name': item['name'],
                         'adventure_name': item.get('adventure_name'),
                         'submitted': item.get('submitted'),
                         'public': item.get('public'),
                         'number_lines': item['code'].count('\n') + 1
                         }
                    )
        return jinja_partials.render_partial("for-teachers/classes/student-programs.html",
                                             programs_per_user=programs,
                                             adventure_names=adventure_names,
                                             student=student
                                             )

    @route("/get_student_programs/<student>", methods=["GET"])
    @requires_teacher
    def show_students_programs(self, user, student):
        result = self.db.programs_for_user(student)

        if hedy_content.Adventures(g.lang).has_adventures():
            adventures = hedy_content.Adventures(g.lang).get_adventure_keyname_name_levels()
        else:
            adventures = hedy_content.Adventures("en").get_adventure_keyname_name_levels()

        adventure_names = {}
        for adv_key, adv_dic in adventures.items():
            for name, _ in adv_dic.items():
                adventure_names[adv_key] = hedy_content.get_localized_name(name, g.keyword_lang)

        teacher_adventures = self.db.get_teacher_adventures(user["username"])
        for adventure in teacher_adventures:
            adventure_names[adventure['id']] = adventure['name']
        programs = []
        for item in result:
            date = utils.delta_timestamp(item['date'])
            # This way we only keep the first 4 lines to show as preview to the user
            preview_code = "\n".join(item['code'].split("\n")[:4])
            if item.get('is_modified', True):
                programs.append(
                    {'id': item['id'],
                     'preview_code': preview_code,
                     'code': item['code'],
                     'date': date,
                     'level': item['level'],
                     'name': item['name'],
                     'adventure_name': item.get('adventure_name'),
                     'submitted': item.get('submitted'),
                     'public': item.get('public'),
                     'number_lines': item['code'].count('\n') + 1
                     }
                )
        return jinja_partials.render_partial("incl/programs_loop.html",
                                             programs=programs,
                                             adventure_names=adventure_names,
                                             student=student
                                             )

    @route("/class/<class_id>/preview", methods=["GET"])
    @requires_login
    def preview_class_as_teacher(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        preview_level = request.args.get("level", default=None, type=int)
        session["preview_class"] = {
            "id": Class["id"],
            "name": Class["name"],
        }

        if preview_level and 1 <= preview_level <= hedy.HEDY_MAX_LEVEL:
            return redirect(f"/hedy/{preview_level}")
        return redirect("/hedy")

    @route("/clear-preview-class", methods=["GET"])
    # Note: we explicitly do not need login here, anyone can exit preview mode
    def clear_preview_class(self):
        utils.remove_class_preview()
        return redirect("/for-teachers")

    @route("/class/<class_id>/programs/<username>", methods=["GET", "POST"])
    @requires_teacher
    def public_programs(self, user, class_id, username):
        Class = self.db.get_class(class_id)
        if not Class:
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        from_user = username or request.args.get("user")
        if not from_user and not is_admin(user):
            return utils.error_page(error=404, ui_message=gettext("no_programs"))

        allowed_to_edit = session.get("class_id", False) and utils.can_edit_class(user, Class)

        if from_user and not utils.can_edit_class(user, Class):
            return utils.error_page(error=401, ui_message=gettext('not_teacher'))

        # We request our own page -> also get the public_profile settings
        public_profile = None
        if allowed_to_edit:
            public_profile = self.db.get_public_profile_settings(from_user)

        level = request.args.get('level', default=None, type=str) or None
        adventure = request.args.get('adventure', default=None, type=str) or None
        page = request.args.get('page', default=None, type=str)
        filter = request.args.get('filter', default=None, type=str)
        submitted = True if filter == 'submitted' else None

        result = self.db.filtered_programs_for_user(from_user,
                                                    level=level,
                                                    adventure=adventure,
                                                    submitted=submitted,
                                                    pagination_token=page,
                                                    public=True,
                                                    limit=10)

        programs = []
        for item in result:
            date = utils.delta_timestamp(item['date'])
            # This way we only keep the first 4 lines to show as preview to the user
            preview_code = "\n".join(item['code'].split("\n")[:4])
            programs.append(
                {'id': item['id'],
                 'preview_code': preview_code,
                 'code': item['code'],
                 'date': date,
                 'level': item['level'],
                 'name': item['name'],
                 'adventure_name': item.get('adventure_name'),
                 'submitted': item.get('submitted'),
                 'public': item.get('public'),
                 'number_lines': item['code'].count('\n') + 1
                 }
            )

        keyword_lang = g.keyword_lang
        adventure_names = hedy_content.Adventures(g.lang).get_adventure_names(keyword_lang)

        next_page_url = url_for('app.programs_page', **dict(request.args, page=result.next_page_token)
                                ) if result.next_page_token else None

        return render_template(
            'programs.html',
            programs=programs,
            page_title=gettext('title_programs'),
            current_page='for-teachers',
            from_user=from_user,
            public_profile=public_profile,
            adventure_names=adventure_names,
            max_level=hedy.HEDY_MAX_LEVEL,
            next_page_url=next_page_url,
            class_id=class_id,
            second_teachers_programs=True)

    @route("/customize-class/<class_id>", methods=["GET"])
    @requires_login
    def get_class_customization_page(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        session['class_id'] = class_id
        customizations, adventures, adventure_names, available_adventures, min_level = \
            self.get_class_info(user, class_id, migrate_customizations=True)

        return render_template(
            "customize-class.html",
            page_title=gettext("title_customize-class"),
            class_info={"name": Class["name"], "id": Class["id"], "teacher": Class["teacher"]},
            max_level=hedy.HEDY_MAX_LEVEL,
            customizations=customizations,
            adventures=adventures,
            adventure_names=adventure_names,
            available_adventures=available_adventures,
            custom_adventures=list(dict.fromkeys(
                [item for sublist in available_adventures.values() for item in sublist if item.is_teacher_adventure])),
            adventures_default_order=hedy_content.adventures_order_per_level(),
            current_page="for-teachers",
            min_level=min_level,
            class_id=class_id,
            javascript_page_options=dict(
                page='customize-class',
                class_id=class_id
            ))

    def _update_class_content_to_latest(self, user, class_id):
        session["class_id"] = class_id
        customizations, _, _, _, _ = self.get_class_info(
            user, class_id, migrate_customizations=True
        )

        content_adventures = hedy_content.adventures_order_per_level()
        db_adventures = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        for level, default_adventures in content_adventures.items():
            for adventure in default_adventures:
                db_adventures[str(level)].append(
                    {"name": adventure, "from_teacher": False}
                )
        if "levels" in customizations:
            levels = [
                level
                for level in customizations["levels"]
                if level <= hedy.HEDY_MAX_LEVEL
            ]
        else:
            levels = [i for i in range(1, hedy.HEDY_MAX_LEVEL + 1)]
        customizations["levels"] = levels
        opening_dates = {
            level: date
            for level, date in customizations.get("opening_dates", {}).items()
            if int(level) <= hedy.HEDY_MAX_LEVEL
        }
        customizations["opening_dates"] = opening_dates
        for level, adventures_list in customizations.get(
            "sorted_adventures", {}
        ).items():
            if int(level) > hedy.HEDY_MAX_LEVEL:
                continue
            for adventure in adventures_list:
                if adventure["from_teacher"]:
                    db_adventures[level].append(adventure)

        customizations["sorted_adventures"] = db_adventures
        _set_customizations_content_version(customizations)

        self.db.update_class_customizations(customizations)

    @route("/legacy/update-content/<class_id>", methods=["POST"])
    @requires_login
    def update_class_content_legacy(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        self._update_class_content_to_latest(user, class_id)

        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        class_customizations = self._get_class_customizations_map(teacher_classes)
        return render_partial(
            "htmx-classes-table.html",
            teacher_classes=teacher_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
        )

    @route("/update-content/<class_id>", methods=["POST"])
    @requires_login
    def update_class_content_redesign(self, user, class_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_class_error")
            )
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        self._update_class_content_to_latest(user, class_id)

        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        class_customizations = self._get_class_customizations_map(teacher_classes)
        active_classes, archived_classes = self._split_teacher_classes_by_archive_state(teacher_classes)
        return render_partial(
            "for-teachers/classes/htmx-classes-sections.html",
            active_classes=active_classes,
            archived_classes=archived_classes,
            class_customizations=class_customizations,
            last_content_version=hedy_content.LAST_CONTENT_VERSION,
        )

    # Disabling the load-survey route until the survey UI is redesigned
    # Explicitly not removing the code because it should be used again after the redesign
    # @route("/load-survey/<class_id>", methods=["POST"])
    def load_survey(self, class_id):
        survey_id, description, questions, total_questions, survey_later = self.class_survey(class_id)
        return render_partial('htmx-survey.html', survey_id=survey_id, description=description,
                              questions=questions, survey_later=survey_later, click='yes')

    def class_survey(self, class_id):
        description = ""
        survey_id = "class" + '_' + class_id
        description = gettext("class_survey_description")
        survey_later = gettext("class_survey_later")
        questions = []
        total_questions = 4

        survey = self.db.get_survey(survey_id)
        if not survey:
            self.db.store_survey(dict(id=f"{survey_id}"))
            survey = self.db.get_survey(survey_id)
        elif survey.get('skip') is True or survey.get('skip') == date.today().isoformat():
            return "", "", "", "", ""

        questions.append(gettext("class_survey_question1"))
        questions.append(gettext("class_survey_question2"))
        questions.append(gettext("class_survey_question3"))
        questions.append(gettext("class_survey_question4"))
        unanswered_questions, translate_db = utils.get_unanswered_questions(survey, questions)
        if translate_db:
            self.db.add_survey_responses(survey_id, translate_db)
        return survey_id, description, unanswered_questions, total_questions, survey_later

    @route("/get-customization-level", methods=["GET"])
    @requires_login
    def change_dropdown_level(self, user):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        level = request.args.get('level')
        customizations, adventures, adventure_names, available_adventures, _ = self.get_class_info(
            user, session['class_id'])

        return render_partial('customize-class/partial-sortable-adventures.html',
                              level=level,
                              customizations=customizations,
                              adventures=adventures,
                              max_level=hedy.HEDY_MAX_LEVEL,
                              adventure_names=adventure_names,
                              adventures_default_order=hedy_content.adventures_order_per_level(),
                              available_adventures=available_adventures,
                              class_id=session['class_id'])

    # TODO: remove this!
    @staticmethod
    def reorder_adventures(adventures: list, from_sorted_adv_class=False):
        pass

    @route("/add-adventure/level/<level>", methods=["POST"])
    @requires_login
    def add_adventure(self, user, level):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        adventure_id = request.form.get('adventure_id')
        customizations, adventures, adventure_names, available_adventures, _ = self.get_class_info(
            user, session['class_id'])
        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures([Class], user["username"])
        teacher_adventures += second_teacher_adventures
        is_teacher_adventure = self.is_adventure_from_teacher(adventure_id, teacher_adventures)

        customizations['sorted_adventures'][level].append({'name': adventure_id, 'from_teacher': is_teacher_adventure})
        sorted_adventure = SortedAdventure(short_name=adventure_id,
                                           long_name=adventure_names[adventure_id],
                                           is_teacher_adventure=is_teacher_adventure,
                                           is_command_adventure=adventure_id in hedy_content.KEYWORDS_ADVENTURES)

        adventures[int(level)].append(sorted_adventure)
        self.reorder_adventures(adventures[int(level)], from_sorted_adv_class=True)
        self.reorder_adventures(customizations['sorted_adventures'][level])
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user['email'])
        available_adventures = self.get_unused_adventures(adventures, teacher_adventures, adventure_names)

        return render_partial('customize-class/partial-sortable-adventures.html',
                              level=level,
                              customizations=customizations,
                              adventures=adventures,
                              max_level=hedy.HEDY_MAX_LEVEL,
                              adventure_names=adventure_names,
                              adventures_default_order=hedy_content.adventures_order_per_level(),
                              available_adventures=available_adventures,
                              class_id=session['class_id'])

    @route("/remove-adventure", methods=["POST"])
    @requires_login
    def remove_adventure_from_class(self, user):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        adventure_id = request.args.get('adventure_id')
        level = request.args.get('level')
        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures([Class], user["username"])
        teacher_adventures += second_teacher_adventures

        is_teacher_adventure = self.is_adventure_from_teacher(adventure_id, teacher_adventures)
        customizations, adventures, adventure_names, available_adventures, _ = self.get_class_info(
            user, session['class_id'])
        customizations['sorted_adventures'][level].remove({'name': adventure_id, 'from_teacher': is_teacher_adventure})
        sorted_adventure = SortedAdventure(short_name=adventure_id,
                                           long_name=adventure_names[adventure_id],
                                           is_teacher_adventure=is_teacher_adventure,
                                           is_command_adventure=adventure_id in hedy_content.KEYWORDS_ADVENTURES)
        adventures[int(level)].remove(sorted_adventure)
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user['email'])
        available_adventures = self.get_unused_adventures(adventures, teacher_adventures, adventure_names)

        return render_partial('customize-class/partial-sortable-adventures.html',
                              level=level,
                              customizations=customizations,
                              adventures=adventures,
                              max_level=hedy.HEDY_MAX_LEVEL,
                              adventure_names=adventure_names,
                              adventures_default_order=hedy_content.adventures_order_per_level(),
                              available_adventures=available_adventures,
                              class_id=session['class_id'])

    @route("/sort-adventures", methods=["POST"])
    @requires_login
    def sort_adventures_in_class(self, user):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        customizations, adventures, adventure_names, available_adventures, _ = self.get_class_info(
            user, session['class_id'])
        level = request.args.get('level')
        adventures_from_request = request.form.getlist('adventure')
        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures([Class], user["username"])
        teacher_adventures += second_teacher_adventures
        customizations['sorted_adventures'][level] = []
        adventures[int(level)] = []
        for adventure in adventures_from_request:
            is_teacher_adventure = self.is_adventure_from_teacher(adventure, teacher_adventures)
            customizations['sorted_adventures'][level].append({'name': adventure, 'from_teacher': is_teacher_adventure})
            sorted_adventure = SortedAdventure(short_name=adventure,
                                               long_name=adventure_names[adventure],
                                               is_teacher_adventure=is_teacher_adventure,
                                               is_command_adventure=adventure in hedy_content.KEYWORDS_ADVENTURES)
            adventures[int(level)].append(sorted_adventure)

        self.reorder_adventures(adventures[int(level)], from_sorted_adv_class=True)
        self.reorder_adventures(customizations['sorted_adventures'][level])
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user['email'])

        return render_partial('customize-class/partial-sortable-adventures.html',
                              level=level,
                              customizations=customizations,
                              adventures=adventures,
                              max_level=hedy.HEDY_MAX_LEVEL,
                              adventure_names=adventure_names,
                              adventures_default_order=hedy_content.adventures_order_per_level(),
                              available_adventures=available_adventures,
                              class_id=session['class_id'])

    def get_class_info(self, user, class_id, migrate_customizations=False):
        if hedy_content.Adventures(g.lang).has_adventures():
            default_adventures = hedy_content.Adventures(g.lang).get_adventure_keyname_name_levels()
        else:
            default_adventures = hedy_content.Adventures("en").get_adventure_keyname_name_levels()

        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures(
            [self.db.get_class(class_id)], user["username"])
        teacher_adventures += second_teacher_adventures
        customizations = self.db.get_class_customizations(class_id)

        # Initialize the data structures that will hold the adventures for each level
        adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL+1)}

        min_level = 1
        adventure_names = {}
        for adv_key, adv_dic in default_adventures.items():
            for name, _ in adv_dic.items():
                adventure_names[adv_key] = hedy_content.get_localized_name(name, g.keyword_lang)

        for adventure in teacher_adventures:
            adventure_names[adventure['id']] = adventure['name']

        # START HERE
        # Check how to deal with usages of this endpoint through other endpoints
        if migrate_customizations:
            if customizations:
                # in case this class has thew new way to select adventures
                if 'sorted_adventures' in customizations:
                    # remove from customizations adventures that we have removed
                    self.purge_customizations(customizations['sorted_adventures'],
                                              default_adventures, teacher_adventures)
                # it uses the old way so convert it to the new one
                elif 'adventures' in customizations:
                    customizations['sorted_adventures'] = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
                    for adventure, levels in customizations['adventures'].items():
                        for level in levels:
                            customizations['sorted_adventures'][str(level)].append(
                                {"name": adventure, "from_teacher": False})
                customizations["updated_by"] = user["username"]
                self.db.update_class_customizations(customizations)
                min_level = 1 if customizations['levels'] == [] else min(customizations['levels'])
            else:
                # Since it doesn't have customizations loaded, we create a default customization object.
                # This makes further updating with HTMX easier
                adventures_to_db = {}
                for level, default_adventures in hedy_content.adventures_order_per_level().items():
                    adventures_to_db[str(level)] = [{'name': adventure, 'from_teacher': False}
                                                    for adventure in default_adventures]

                customizations = {
                    "id": class_id,
                    "levels": [i for i in range(1, hedy.HEDY_MAX_LEVEL + 1)],
                    "opening_dates": {},
                    "other_settings": [],
                    "level_thresholds": {},
                    "sorted_adventures": adventures_to_db,
                    "updated_by": user["username"],
                    "quiz_parsons_tabs_migrated": True,
                }
                _set_customizations_content_version(customizations)
                self.db.update_class_customizations(customizations)
        sorted_adventures = {
            k: v for k, v in customizations.get('sorted_adventures', {}).items() if int(k) <= hedy.HEDY_MAX_LEVEL
        }

        for level, sorted_adventures in sorted_adventures.items():
            for adventure in sorted_adventures:
                if adventure['name'] in adventure_names:
                    sorted_adventure = SortedAdventure(short_name=adventure['name'],
                                                       long_name=adventure_names[adventure['name']],
                                                       is_command_adventure=adventure['name']
                                                       in hedy_content.KEYWORDS_ADVENTURES,
                                                       is_teacher_adventure=adventure['from_teacher'])
                adventures[int(level)].append(sorted_adventure)

        available_adventures = self.get_unused_adventures(adventures, teacher_adventures, adventure_names)

        return customizations, adventures, adventure_names, available_adventures, min_level

    # Remove adventures from customizations that aren't in use anymore
    # They can be default and therefore we removed then, or from the teacher
    # and tehrefore removed by the user.
    # Default adventures are also removed from levels where they are no longer
    # part of the default order (e.g. because their content moved to another level),
    # since students would not see them there anyway.
    def purge_customizations(self, sorted_adventures, adventures, teacher_adventures):
        teacher_adventures_set = {adventure['id'] for adventure in teacher_adventures}
        order_per_level = hedy_content.adventures_order_per_level()
        for level, adventure_list in sorted_adventures.items():
            level_order = order_per_level.get(int(level), [])
            for adventure in list(adventure_list):
                if adventure['name'] in teacher_adventures_set:
                    continue
                if adventure['name'] not in adventures or adventure['name'] not in level_order:
                    adventure_list.remove(adventure)

    def get_unused_adventures(self, adventures, teacher_adventures_db, adventure_names):
        available_adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL+1)}
        default_adventures = {i: set() for i in range(1, hedy.HEDY_MAX_LEVEL+1)}
        teacher_adventures = {i: set() for i in range(1, hedy.HEDY_MAX_LEVEL+1)}

        for level, level_default_adventures in hedy_content.adventures_order_per_level().items():
            for short_name in level_default_adventures:
                adventure = SortedAdventure(short_name=short_name,
                                            long_name=adventure_names.get(short_name, short_name),
                                            is_teacher_adventure=False,
                                            is_command_adventure=short_name in hedy_content.KEYWORDS_ADVENTURES)
                default_adventures[level].add(adventure)

        for teacher_adventure in teacher_adventures_db:
            adventure = SortedAdventure(short_name=teacher_adventure['id'],
                                        long_name=teacher_adventure['name'],
                                        is_teacher_adventure=True,
                                        is_command_adventure=False,
                                        is_second_teacher_adventure=teacher_adventure.get('why') == 'shared_class',
                                        shared_class_name=teacher_adventure.get('why_class', ''),)
            # levels=teacher_adventure.get("levels", []))
            for level in teacher_adventure.get("levels", [teacher_adventure.get("level")]):
                if int(level) > hedy.HEDY_MAX_LEVEL:
                    continue
                teacher_adventures[int(level)].add(adventure)

        for level in range(1, hedy.HEDY_MAX_LEVEL + 1):
            adventures_set = set(adventures[level])
            available_teacher_adventures = teacher_adventures[level].difference(adventures_set)
            available_default_adventures = default_adventures[level].difference(adventures_set)
            available_adventures[level] = list(available_teacher_adventures.union(available_default_adventures))
            available_adventures[level].sort(key=lambda item: item.long_name.upper())

        return available_adventures

    def is_adventure_from_teacher(self, adventure_id, teacher_adventures):
        is_teacher_adventure = False
        for adventure in teacher_adventures:
            if adventure_id == adventure['id']:
                is_teacher_adventure = True
        return is_teacher_adventure

    @route("/restore-customizations", methods=["POST"])
    @requires_teacher
    def restore_customizations_to_default(self, user):
        class_id = session["class_id"]
        level = request.args.get("level")

        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures(
            [Class], user["username"]
        )
        teacher_adventures += second_teacher_adventures

        customizations, adventures, adventure_names, available_adventures, _ = (
            self.get_class_info(user, session["class_id"])
        )

        db_adventures = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        for (
            lvl,
            default_adventures,
        ) in hedy_content.adventures_order_per_level().items():
            for adventure in default_adventures:
                db_adventures[str(lvl)].append(
                    {"name": adventure, "from_teacher": False}
                )
                sorted_adventure = SortedAdventure(
                    short_name=adventure,
                    long_name=adventure_names.get(adventure, adventure),
                    is_command_adventure=adventure in hedy_content.KEYWORDS_ADVENTURES,
                    is_teacher_adventure=False,
                )
                adventures[lvl].append(sorted_adventure)

        for adventure in teacher_adventures:
            available_adventures[int(adventure["level"])].append(
                {"name": adventure["id"], "from_teacher": True}
            )

        customizations = {
            "id": class_id,
            "levels": [i for i in range(1, hedy.HEDY_MAX_LEVEL + 1)],
            "opening_dates": {},
            "other_settings": [],
            "level_thresholds": {},
            "sorted_adventures": db_adventures,
            "restored_by": user["username"],
            "updated_by": user["username"],
        }
        _set_customizations_content_version(customizations)

        self.db.update_class_customizations(customizations)
        available_adventures = self.get_unused_adventures(
            adventures, teacher_adventures, adventure_names
        )

        return render_partial(
            "customize-class/partial-sortable-adventures.html",
            level=level,
            customizations=customizations,
            adventures=adventures,
            max_level=hedy.HEDY_MAX_LEVEL,
            adventure_names=adventure_names,
            adventures_default_order=hedy_content.adventures_order_per_level(),
            available_adventures=available_adventures,
            class_id=session["class_id"],
        )

    @route("/restore-adventures/level/<level>", methods=["POST"])
    @requires_teacher
    def restore_adventures_to_default(self, user, level):
        class_id = session['class_id']
        Class = self.db.get_class(class_id)

        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        customizations, adventures, adventure_names, available_adventures, _ = self.get_class_info(
            user, session['class_id'])

        teacher_adventures = list(self.db.get_teacher_adventures(user["username"]))
        second_teacher_adventures = self.db.get_second_teacher_adventures([Class], user["username"])
        teacher_adventures += second_teacher_adventures

        db_adventures = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        adventures = {i: [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        for lvl, default_adventures in hedy_content.adventures_order_per_level().items():
            for adventure in default_adventures:
                db_adventures[str(lvl)].append({'name': adventure, 'from_teacher': False})
                sorted_adventure = SortedAdventure(short_name=adventure,
                                                   long_name=adventure_names[adventure],
                                                   is_command_adventure=adventure in hedy_content.KEYWORDS_ADVENTURES,
                                                   is_teacher_adventure=False)
                adventures[lvl].append(sorted_adventure)

        customizations['sorted_adventures'] = db_adventures
        _set_customizations_content_version(customizations)

        available_adventures = self.get_unused_adventures(adventures, teacher_adventures, adventure_names)
        self.db.update_class_customizations(customizations)

        return render_partial('customize-class/partial-sortable-adventures.html',
                              level=level,
                              customizations=customizations,
                              adventures=adventures,
                              max_level=hedy.HEDY_MAX_LEVEL,
                              adventure_names=adventure_names,
                              adventures_default_order=hedy_content.adventures_order_per_level(),
                              available_adventures=available_adventures,
                              class_id=session['class_id'])

    @route("/restore-adventures-modal/level/<level>", methods=["GET"])
    @requires_teacher
    def get_restore_adventures_modal(self, user, level):
        Class = self.db.get_class(session['class_id'])
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        modal_text = gettext('reset_adventure_prompt')
        htmx_endpoint = f'/for-teachers/restore-adventures/level/{level}'
        htmx_target = "#adventure_dragger"
        htmx_swap = "outerHTML"
        htmx_indicator = "#indicator"
        return render_partial('modal/htmx-modal-confirm.html',
                              modal_text=modal_text,
                              htmx_endpoint=htmx_endpoint,
                              htmx_target=htmx_target,
                              htmx_swap=htmx_swap,
                              htmx_indicator=htmx_indicator)

    @route("/customize-class/<class_id>", methods=["POST"])
    @requires_teacher
    def update_customizations(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        body = request.json
        # Validations
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)
        if not isinstance(body.get("levels"), list):
            return make_response(gettext("request_invalid"), 400)
        if not isinstance(body.get("other_settings"), list):
            return make_response(gettext("request_invalid"), 400)
        if not isinstance(body.get("opening_dates"), dict):
            return make_response(gettext("request_invalid"), 400)
        if not isinstance(body.get("level_thresholds"), dict):
            return make_response(gettext("request_invalid"), 400)
        # Values are always strings from the front-end -> convert to numbers
        levels = [int(i) for i in body["levels"]]

        opening_dates = body["opening_dates"].copy()
        for level, timestamp in body.get("opening_dates").items():
            if len(timestamp) < 1:
                opening_dates.pop(level)
            else:
                try:
                    opening_dates[level] = utils.datetotimeordate(timestamp)
                except BaseException:
                    return make_response(gettext("request_invalid"), 400)

        level_thresholds = {}
        customizations = self.db.get_class_customizations(class_id)
        dashboard = customizations.get("dashboard_customization", {})
        live_statistics_levels = dashboard.get("selected_levels", [1])
        customizations = {
            "id": class_id,
            "levels": levels,
            "opening_dates": opening_dates,
            "other_settings": body["other_settings"],
            "level_thresholds": level_thresholds,
            "sorted_adventures": customizations["sorted_adventures"],
            "dashboard_customization": {"selected_levels": live_statistics_levels},
            "updated_by": user["username"],
        }

        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user["email"])
        response = {"success": gettext("class_customize_success")}

        return make_response(response, 200)

    @route("/create-accounts/<class_id>", methods=["GET"])
    @requires_teacher
    def create_accounts(self, user, class_id):
        Class = self.db.get_class(class_id)
        if not Class:
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))
        if not utils.can_edit_class(user, Class) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("no_such_class"))

        return render_template(
            "create-accounts.html",
            current_class=Class,
            javascript_page_options=dict(page='create-accounts'))

    @route("/create-accounts", methods=["POST"])
    @requires_teacher
    def store_accounts(self, user):
        body = request.json

        # Validations
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)
        if not isinstance(body.get("class"), str):
            return make_response(gettext("request_invalid"), 400)
        if not isinstance(body.get("generate_passwords"), bool):
            return make_response(gettext("request_invalid"), 400)
        if not isinstance(body.get("accounts"), str):
            return make_response(gettext("request_invalid"), 400)

        # Validate number of accounts
        lines = [line.strip() for line in body["accounts"].split("\n") if line.strip()]
        if not lines:
            return make_response(gettext("no_accounts"), 400)
        elif len(lines) > 100:
            return make_response(gettext('too_many_accounts'), 400)

        separator = ';'
        if body["generate_passwords"]:
            # If usernames contain a separator, probably the user forgot to check the auto-generate passwords
            usernames_with_separator = [usr for usr in lines if separator in usr]
            if usernames_with_separator:
                err = safe_format(gettext('username_contains_separator'), usernames=', '.join(usernames_with_separator))
                return make_response({"error": err}, 400)

            accounts = [(user.lower(), utils.random_password_generator()) for user in lines]
        else:

            accounts, incorrect_lines = self._extract_account_info(lines, separator)
            if incorrect_lines:
                # If lines don't have separators, probably the user forgot to uncheck the auto-generate passwords
                if all([separator not in line for line in incorrect_lines]):
                    err = safe_format(gettext('all_rows_missing_separator'), rows=', '.join(incorrect_lines))
                    return make_response({"error": err}, 400)
                else:
                    # If only some lines don't have separators, then the user made an error somewhere
                    err = safe_format(gettext('some_rows_missing_separator'), rows=', '.join(incorrect_lines))
                    return make_response({"error": err}, 400)

            # Validate passwords length
            invalid_passwords = [pwd for (_, pwd) in accounts if len(pwd) < 6]
            if invalid_passwords:
                err = safe_format(gettext('passwords_too_short'), passwords=', '.join(invalid_passwords))
                return make_response({"error": err}, 400)

        # Validate usernames length
        invalid_usernames = [usr for (usr, _) in accounts if len(usr) < 3]
        if invalid_usernames:
            err = safe_format(gettext('usernames_too_short'), usernames=', '.join(invalid_usernames))
            return make_response({"error": err}, 400)

        # Validate the characters in the usernames, for both ways of entering accounts
        invalid_usernames = [usr for (usr, _) in accounts if has_invalid_username_characters(usr)]
        if invalid_usernames:
            err = safe_format(gettext('usernames_invalid_characters'), usernames=escape(', '.join(invalid_usernames)))
            return make_response({"error": err}, 400)

        # Validate that the user supplied no duplicate usernames
        usernames = [usr for (usr, _) in accounts]
        duplicates_in_input = [usr for usr in usernames if usernames.count(usr) > 1]
        if duplicates_in_input:
            err = safe_format(gettext('provided_username_duplicates'),
                              usernames=', '.join(list(set(duplicates_in_input))))
            return make_response({"error": err}, 400)

        # Validate that the usernames do not exist in the db
        duplicates_in_db = [usr for (usr, _) in accounts if self.db.user_by_username(usr)]
        if duplicates_in_db:
            err = safe_format(gettext('usernames_unavailable'), usernames=', '.join(duplicates_in_db))
            return make_response({"error": err}, 400)

        # Validate the class
        classes = self.db.get_teacher_classes(user["username"], True)
        class_ = next(iter([c for c in classes if c['id'] == body['class']]), None)
        if not class_:
            return make_response(gettext("request_invalid"), 404)
        # Note that the teacher creating the account might be a second teacher for the class
        # In this case, we link the student account to the main teacher
        teacher = class_.get("teacher")

        # Now, actually store the users in the db
        for usr, pwd in accounts:
            # Set the current teacher language and keyword language as new account language
            user = {'username': usr, 'password': pwd, 'language': g.lang, 'keyword_language': g.keyword_lang}
            store_new_student_account(self.db, user, teacher)
            self.db.add_student_to_class(body["class"], usr)
        response = {"accounts": [{"username": usr, "password": pwd} for usr, pwd in accounts]}
        return make_response(response, 200)

    @staticmethod
    def _extract_account_info(lines, separator):
        correct_lines: list[tuple[str, str]] = []
        incorrect_lines = []
        for line in lines:
            account = line.split(separator)
            if len(account) < 2:
                incorrect_lines.append(line)
            else:
                usr = account[0].strip()
                pwd = separator.join(account[1:]).strip()
                if not usr or not pwd:
                    incorrect_lines.append(line)
                else:
                    correct_lines.append((usr.lower(), pwd))
        return correct_lines, incorrect_lines

    @route("/customize-adventure/view/<adventure_id>", methods=["GET"])
    @requires_login
    def view_adventure(self, user, adventure_id):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_adventure_error"))
        adventure = self.db.get_adventure(adventure_id)
        if not adventure:
            return utils.error_page(error=404, ui_message=gettext("no_such_adventure"))
        if adventure["creator"] != user["username"] and not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_adventure_error"))

        # Add level to the <pre> tag to let syntax highlighting know which highlighting we need!
        adventure["content"] = adventure["content"].replace(
            "<pre>", "<pre class='no-copy-button' level='" + str(adventure["level"]) + "'>"
        )
        adventure["content"] = safe_format(adventure["content"], **hedy_content.KEYWORDS.get(g.keyword_lang))

        return render_template(
            "view-adventure.html",
            adventure=adventure,
            page_title=gettext("title_view-adventure"),
            current_page="for-teachers",
        )

    @staticmethod
    def create_basic_adventure(user, adventure_id=None):
        if not adventure_id:
            adventure_id = uuid.uuid4().hex
        return {
            "id": adventure_id,
            "date": utils.timems(),
            "creator": user["username"],
            "name": "",
            "classes": [],
            "levels": [],
            "content": "",
            "public": 0,
            "language": g.lang,
        }

    @route("/customize-adventure", methods=["GET"])
    @requires_teacher
    def get_new_adventure(self, user):
        class_id = request.args.get("class_id")
        level = request.args.get("level")
        adventure_name = request.args.get("name", "")

        adventure_id = uuid.uuid4().hex
        adventure = self.create_basic_adventure(user, adventure_id)

        if level:
            adventure["level"] = int(level)
            adventure["levels"] = [level]

        if class_id:
            session['class_id'] = class_id
            adventure["classes"] = [class_id]

        if isinstance(adventure_name, str):
            adventure["name"] = adventure_name.strip()

        session["new_adventure"] = adventure
        return redirect(f"/for-teachers/customize-adventure/{adventure['id']}?new_adventure=1")

    def _render_customize_adventure_page(
        self,
        user,
        adventure_id,
        template_name,
        *,
        javascript_page="customize-adventure",
    ):
        if not adventure_id:
            return make_response(gettext("adventure_empty"), 400)
        if not isinstance(adventure_id, str):
            return make_response(gettext("adventure_name_invalid"), 400)

        adventure = self.db.get_adventure(adventure_id)
        if not adventure and request.args.get("new_adventure"):
            adventure = session.get(
                "new_adventure", self.create_basic_adventure(user, adventure_id)
            )

        if not adventure:
            return utils.error_page(
                error=404, ui_message=gettext("retrieve_adventure_error")
            )
        if adventure["creator"] != user["username"] and not is_teacher(user):
            return utils.error_page(
                error=401, ui_message=gettext("retrieve_adventure_error")
            )

        adventure["content"] = safe_format(
            adventure["content"], **hedy_content.KEYWORDS.get(g.keyword_lang)
        )
        adventure["solution_example"] = safe_format(
            adventure.get("solution_example", ""),
            **hedy_content.KEYWORDS.get(g.keyword_lang),
        )

        # We don't change adventure["content"] because it's used in the editor, while this is for previwing only.
        preview_content, adventure["example_code"] = halve_adventure_content(
            adventure["content"]
        )

        # Now it gets a bit complex, we want to get the teacher classes as well as the customizations
        # This is a quite expensive retrieval, but we should be fine as this page is not called often
        # We only need the name, id and if it already has the adventure set as data to the front-end
        classes = self.db.get_teacher_classes(user["username"], True)
        adventure_used_in_classes = []
        current_levels = {str(level) for level in adventure.get("levels", [])}

        def level_sort_key(level_value):
            try:
                return int(level_value)
            except (TypeError, ValueError):
                return level_value

        for Class in classes:
            customizations = self.db.get_class_customizations(Class.get("id")) or {}
            sorted_adventures = customizations.get("sorted_adventures", {})
            used_levels = []

            for level, adventures_for_level in sorted_adventures.items():
                if any(
                    adv
                    for adv in adventures_for_level
                    if adv.get("name") == adventure.get("id")
                ):
                    used_levels.append(str(level))

            if not used_levels:
                continue

            used_levels = sorted(set(used_levels), key=level_sort_key)
            invalid_levels = sorted(
                [level for level in used_levels if level not in current_levels],
                key=level_sort_key,
            )

            adventure_used_in_classes.append(
                {
                    "name": Class.get("name"),
                    "id": Class.get("id"),
                    "teacher": Class.get("teacher"),
                    "students": Class.get("students", []),
                    "date": Class.get("date"),
                    "used_levels": used_levels,
                    "invalid_levels": invalid_levels,
                    "has_invalid_levels": len(invalid_levels) > 0,
                }
            )

        return render_template(
            template_name,
            page_title=gettext("title_customize-adventure"),
            adventure=adventure,
            adventure_classes=adventure_used_in_classes,
            all_classes=classes,
            username=user["username"],
            max_level=hedy.HEDY_MAX_LEVEL,
            # TODO: update tags to be {name, canEdit} where canEdit is true if currentUser is the creator.
            adventure_tags=adventure.get("tags", []),
            level=adventure.get("level", ""),
            content=preview_content,
            js=dict(
                content=adventure.get("content"),
                lang=g.lang,
            ),
            javascript_page_options=dict(
                page=javascript_page,
                lang=g.lang,
                level=adventure.get("level", ""),
                adventures=[adventure],
                initial_tab="",
                current_user_name=user["username"],
                form_id="customize_adventure",
            ),
        )

    @route("/legacy/customize-adventure/<adventure_id>", methods=["GET"])
    @requires_teacher
    def get_adventure_info_legacy(self, user, adventure_id,):
        return self._render_customize_adventure_page(
            user,
            adventure_id,
            "customize-adventure.html",
        )

    @route("/customize-adventure/<adventure_id>", methods=["GET"])
    @requires_teacher
    def get_adventure_info(self, user, adventure_id):
        return self._render_customize_adventure_page(
            user,
            adventure_id,
            "for-teachers/adventures/customize-adventure.html",
        )

    @route("/customize-adventure", methods=["POST"])
    @requires_teacher
    def update_adventure(self, user):
        body = request.json

        # Validations
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)
        if not isinstance(body.get("id"), str):
            return make_response(gettext("adventure_id_invalid"), 400)
        if not isinstance(body.get("name"), str):
            return make_response(gettext("adventure_name_invalid"), 400)
        if not isinstance(body.get("levels"), list) or (isinstance(body.get("levels"), list) and not body["levels"]):
            return make_response(gettext("level_invalid"), 400)
        if not isinstance(body.get("content"), str):
            return make_response(gettext("content_invalid"), 400)
        content_text = BeautifulSoup(body.get("content"), features="html.parser").get_text()
        content_text = content_text.replace("\xa0", "").strip()
        if content_text != "" and len(body.get("content")) < 20:
            return make_response(gettext("adventure_length"), 400)
        if not isinstance(body.get("public"), bool) and not isinstance(body.get("public"), int):
            return make_response(gettext("public_invalid"), 400)
        if 'formatted_content' in body and not isinstance(body.get("formatted_content"), str):
            return make_response(gettext("content_invalid"), 400)
        if not isinstance(body.get("language"), str) or body.get("language") not in hedy_content.ALL_LANGUAGES.keys():
            # we're incrementally integrating language into adventures; i.e., not all adventures have a language field.
            body["language"] = g.lang
            # return gettext("language_invalid"), 400

        current_adventure = self.db.get_adventure(body["id"])
        if not current_adventure:
            current_adventure = session.get("new_adventure", self.create_basic_adventure(user, body["id"]))

        # TODO: instead of not allowing the teacher, let them update the adventure in their relevant classes only.
        elif current_adventure["creator"] != user["username"]:
            return make_response(gettext("unauthorized"), 401)
        current_classes = {}
        if body.get("classes"):
            current_classes = current_adventure.get('classes', [])
        current_levels = []
        if not current_adventure.get('level'):
            current_levels = current_adventure.get('levels', [])

        adventures = self.db.get_teacher_adventures(user["username"])
        for adventure in adventures:
            if adventure["name"] == body["name"] and adventure["id"] != body["id"]:
                return make_response(gettext("adventure_duplicate"), 400)

        # We want to make sure the adventure is valid and only contains correct placeholders
        # Try to parse with our current language, if it fails -> return an error to the user
        # NOTE: format() instead of safe_format() on purpose!
        try:
            body['content'].format(**hedy_content.KEYWORDS.get(g.keyword_lang))
            if 'formatted_solution_code' in body:
                body['formatted_solution_code'].format(**hedy_content.KEYWORDS.get(g.keyword_lang))
        except BaseException:
            return make_response(gettext("something_went_wrong_keyword_parsing"), 400)

        adventure = {
            "date": utils.timems(),
            "creator": user["username"],
            "name": body["name"],
            "classes": body["classes"],
            "level": int(body["levels"][0]),  # TODO: this should be removed gradually.
            "levels": body["levels"],
            "public": 1 if body["public"] else 0,
            "language": body["language"],
            "content": body["content"],
            "formatted_content": body.get("formatted_content", body["content"]),
            "solution_example": body.get("formatted_solution_code"),
        }

        self.db.update_adventure(body["id"], adventure)

        tags = self.db.read_tags(current_adventure.get("tags", []))
        for tag in tags:
            for tag_adventure in tag["tagged_in"]:
                if tag_adventure["id"] == current_adventure["id"]:
                    tag_adventure["public"] = body["public"]
                    tag_adventure["language"] = body["language"]
            self.db.update_tag(tag["id"], {"tagged_in": tag["tagged_in"]})

        if current_levels and current_classes:
            for old_class in current_classes:
                for level in current_levels:
                    if old_class not in body["classes"] or level not in body["levels"]:
                        self.add_adventure_to_class_level(user, old_class, body["id"], level, True)

        for class_id in body["classes"]:
            for level in body["levels"]:
                if level not in current_levels and class_id in current_classes:
                    self.add_adventure_to_class_level(user, class_id, body["id"], level, False)
                elif class_id not in current_classes:
                    self.add_adventure_to_class_level(user, class_id, body["id"], level, False)

        return make_response({"success": gettext("adventure_updated")}, 200)

    @route("/customize-adventure/<adventure_id>/name", methods=["PUT"])
    @requires_teacher
    def rename_adventure(self, user, adventure_id):
        body = request.json
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)

        new_name = body.get("name")
        if not isinstance(new_name, str):
            return make_response(gettext("adventure_name_invalid"), 400)

        new_name = new_name.strip()
        if len(new_name) < 1:
            return make_response(gettext("adventure_empty"), 400)

        adventure = self.db.get_adventure(adventure_id)
        if not adventure:
            session_adventure = session.get("new_adventure")
            if isinstance(session_adventure, dict) and session_adventure.get("id") == adventure_id:
                session_adventure["name"] = new_name
                session["new_adventure"] = session_adventure
                return make_response({}, 200)
            return make_response(gettext("retrieve_adventure_error"), 404)

        if adventure.get("creator") != user["username"]:
            return make_response(gettext("unauthorized"), 401)

        adventures = self.db.get_teacher_adventures(user["username"])
        for teacher_adventure in adventures:
            if teacher_adventure.get("name") == new_name and teacher_adventure.get("id") != adventure_id:
                return make_response(gettext("adventure_duplicate"), 400)

        self.db.update_adventure(adventure_id, {"name": new_name})
        return make_response({}, 200)

    @route("/customize-adventure/<adventure_id>/language", methods=["PUT"])
    @requires_teacher
    def update_adventure_language(self, user, adventure_id):
        body = request.json
        if not isinstance(body, dict):
            return make_response(gettext("ajax_error"), 400)

        language = body.get("language")
        if not isinstance(language, str) or language not in hedy_content.ALL_LANGUAGES.keys():
            return make_response(gettext("language_invalid"), 400)

        try:
            adventure = self.db.get_adventure(adventure_id)
            if not adventure:
                session_adventure = session.get("new_adventure")
                if isinstance(session_adventure, dict) and session_adventure.get("id") == adventure_id:
                    session_adventure["language"] = language
                    session["new_adventure"] = session_adventure
                    return make_response({}, 200)
                return make_response(gettext("retrieve_adventure_error"), 404)

            if adventure.get("creator") != user["username"]:
                return make_response(gettext("unauthorized"), 401)

            self.db.update_adventure(adventure_id, {"language": language})
            return make_response({}, 200)
        except Exception:
            return make_response(gettext("saving_language_failed"), 500)

    @route("/customize-adventure/<adventure_id>", methods=["DELETE"])
    @route("/customize-adventure/<adventure_id>/<owner>", methods=["DELETE"])
    @requires_teacher
    def delete_adventure(self, user, adventure_id, owner=None):
        adventure = self.db.get_adventure(adventure_id)
        if not adventure:
            return utils.error_page(error=404, ui_message=gettext("retrieve_adventure_error"))
        elif adventure["creator"] != user["username"]:
            # in case the current user is a super teacher, they may delete any adventure.
            if not (is_super_teacher(user) and adventure["creator"] == owner):
                return make_response(gettext("unauthorized"), 401)

        self.db.delete_adventure(adventure_id)
        tags = self.db.read_tags(adventure.get("tags", []))
        for tag in tags:
            tagged_in = list(filter(lambda t: t["id"] != adventure_id, tag["tagged_in"]))
            if len(tag["tagged_in"]) != len(tagged_in):  # only update if this adventure was tagged.
                self.db.update_tag(tag["id"], {"tagged_in": tagged_in})

        teacher_classes = self.db.get_teacher_classes(user["username"], True)
        adventures = []
        teacher_adventures = self.db.get_teacher_adventures(user["username"])
        # Get the adventures that are created by my second teachers. This may be confusing to people so
        # annotate the adventures.
        second_teacher_adventures = self.db.get_second_teacher_adventures(teacher_classes, user["username"])
        for adventure in list(teacher_adventures) + second_teacher_adventures:
            adventures.append(
                {
                    "id": adventure.get("id"),
                    "name": adventure.get("name"),
                    "creator": adventure.get("creator"),
                    "author": adventure.get("author"),
                    "date": utils.localized_date_format(adventure.get("date")),
                    "level": adventure.get("level", ""),
                    "levels": adventure.get("levels"),
                    "why": adventure.get("why"),
                    "why_class": render_why_class(adventure),
                }
            )
        return render_partial('htmx-adventures-table.html', teacher_adventures=teacher_adventures)

    @route("/preview-adventure", methods=["POST"])
    def parse_preview_adventure(self):
        body = request.json
        try:
            code = safe_format(body.get("code"), **hedy_content.KEYWORDS.get(g.keyword_lang))
        except BaseException:
            return make_response(gettext("something_went_wrong_keyword_parsing"), 400)
        return make_response({"code": code}, 200)

    def add_adventure_to_class_level(self, user, class_id, adventure_id, level, remove_adv):
        Class = self.db.get_class(class_id)
        if not Class or (not utils.can_edit_class(user, Class) and not is_admin(user)):
            return utils.error_page(error=404, ui_message=gettext("no_such_class"))

        customizations, _, _, _, _ = self.get_class_info(
            user, class_id, migrate_customizations=True)

        is_teacher_adventure = True

        if not remove_adv and any(adventure['name'] == adventure_id
                                  for adventure in customizations['sorted_adventures'][level]):
            return
        if not remove_adv:
            customizations['sorted_adventures'][level].append(
                {'name': adventure_id, 'from_teacher': is_teacher_adventure})
        elif {'name': adventure_id, 'from_teacher': is_teacher_adventure} in customizations['sorted_adventures'][level]:
            customizations['sorted_adventures'][level].remove(
                {'name': adventure_id, 'from_teacher': is_teacher_adventure})

        self.reorder_adventures(customizations['sorted_adventures'][level])
        self.db.update_class_customizations(customizations)
        add_class_customized_to_subscription(user['email'])

    @route("/create-adventure/", methods=["POST"])
    @route("/create-adventure/<class_id>", methods=["POST"])
    @route("/create-adventure/<class_id>/<level>", methods=["POST"])
    @requires_teacher
    def create_adventure(self, user, class_id=None, level=None):
        if not is_teacher(user) and not is_admin(user):
            return utils.error_page(error=401, ui_message=gettext("retrieve_class_error"))

        adventure_id = uuid.uuid4().hex
        name = "AdventureX"
        adventures = self.db.get_teacher_adventures(user["username"])
        for adventure in adventures:
            if adventure["name"] == name:
                name += 'X'
                continue

        if not level:
            level = "1"

        session['class_id'] = class_id
        adventure = {
            "id": adventure_id,
            "date": utils.timems(),
            "creator": user["username"],
            "name": name,
            "classes": [class_id] if class_id is not None else [],
            "level": int(level),
            "levels": [level],
            "content": "",
            "public": 0,
            "language": g.lang,
        }
        self.db.store_adventure(adventure)
        if class_id:
            self.add_adventure_to_class_level(user, class_id, adventure_id, str(level), False)

        return adventure["id"], 200


def _clear_opening_date(customizations, level):
    """Drop the scheduled opening date of a level, if it has one.

    Opening dates can only be set on the legacy customize-class page. The redesigned pages
    have no way to show or change them, so a level with a date in the future would read as
    open there while students silently keep getting sent back to the first open level.
    Toggling a level is an explicit statement about that level, so its schedule goes.
    """
    customizations.get("opening_dates", {}).pop(str(level), None)


def _set_level_availability(customizations, level, enabled):
    """Open or close a single level, leaving every other level untouched."""
    levels = set(customizations.get("levels", []))
    if enabled:
        levels.add(level)
    else:
        levels.discard(level)

    customizations["levels"] = sorted(levels)
    _clear_opening_date(customizations, level)
    return customizations


def get_customizations(db, class_id):
    """
    Retrieves the customizations for a specific class from the database.

    Args:
        db (Database): The database object used to retrieve the customizations.
        class_id (string): The ID of the class for which to retrieve the customizations.

    Returns:
        customizations (dict): A dictionary containing the customizations for the class.
    """
    customizations = db.get_class_customizations(class_id)
    if customizations and 'adventures' in customizations:
        # it uses the old way so convert it to the new one
        customizations['sorted_adventures'] = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
        for adventure, levels in customizations['adventures'].items():
            for level in levels:
                customizations['sorted_adventures'][str(level)].append(
                    {"name": adventure, "from_teacher": False})

        db.update_class_customizations(customizations)
    elif not customizations:
        # Create a new default customizations object in case it doesn't have one
        customizations = _create_customizations(db, class_id)
    return customizations


def _create_customizations(db, class_id, include_adventures=True):
    """
    Create customizations for a given class.

    Args:
        db (Database): The database object.
        class_id (int): The ID of the class.

    Returns:
        customizations (dict): The customizations for the class.
    """
    sorted_adventures = {}
    if include_adventures:
        for lvl, adventures in hedy_content.adventures_order_per_level().items():
            sorted_adventures[str(lvl)] = [{'name': adventure, 'from_teacher': False} for adventure in adventures]
    else:
        sorted_adventures = {str(i): [] for i in range(1, hedy.HEDY_MAX_LEVEL + 1)}
    customizations = {
        "id": class_id,
        "levels": [i for i in range(1, hedy.HEDY_MAX_LEVEL + 1)],
        "opening_dates": {},
        "other_settings": [],
        "level_thresholds": {},
        "sorted_adventures": sorted_adventures,
        "dashboard_customization": {
            "selected_levels": [1]
        },
    }
    _set_customizations_content_version(customizations)
    db.update_class_customizations(customizations)
    return customizations


def _set_customizations_content_version(customizations, content_version=None):
    if content_version is None:
        content_version = hedy_content.LAST_CONTENT_VERSION
    customizations["content_version"] = content_version
    return customizations


def render_why_class(adventure):
    return safe_format(
        gettext('see_adventure_shared_class'),
        class_name=adventure.get("why_class"),
        creator=adventure.get('creator'))


def prepare_workbook_for_template(workbook):
    """Change the workbook contents (in-place) in the way that is expected by the template."""
    line = '_' * 30
    for exercise in workbook['exercises']:
        if isinstance(exercise, str):
            # Some items in the list are just the string "new-page"
            continue

        if exercise['type'] == 'output':
            exercise['title'] = gettext('workbook_output_question_title')
            exercise['icon'] = '💻'
            exercise['text'] = gettext('workbook_output_question_text')

            if 'answer' in exercise.keys():
                a = len(exercise['answer'].split('\n'))
                exercise['lines'] = [line for x in range(a)]
            else:
                pass

        if exercise['type'] == 'circle':
            exercise['title'] = gettext('workbook_circle_question_title')
            exercise['icon'] = '◯'
            goal = exercise['goal']
            exercise['text'] = safe_format(gettext('workbook_circle_question_text'), goal=goal)

        elif exercise['type'] == 'input':
            exercise['title'] = gettext('workbook_input_question_title')
            exercise['icon'] = '🧑‍💻'
            exercise['text'] = gettext('workbook_input_question_text')

            if 'answer' in exercise.keys():
                exercise['lines'] = [line for x in exercise['answer'].split('\n')]
            else:
                pass

            if 'output' in exercise.keys():
                exercise['output'] = [x for x in exercise['output'].split('\n')]
            else:
                pass

        elif exercise['type'] == 'MC-code':
            exercise['title'] = gettext('workbook_multiple_choice_question_title')
            exercise['icon'] = '🤔'
            exercise['text'] = gettext('workbook_multiple_choice_question_text')

        elif exercise['type'] == 'define':
            exercise['title'] = gettext('workbook_define_question_title')  # ''
            exercise['icon'] = '📖'
            word = exercise['word']
            exercise['text'] = safe_format(gettext('workbook_define_question_text'), word=word)
            exercise['lines'] = [line for x in range(int(exercise['lines']))]

        elif exercise['type'] == 'question':
            exercise['title'] = gettext('workbook_open_question_title')  # ''
            exercise['icon'] = '✍️'
            exercise['lines'] = [line for x in range(int(exercise['lines']))]
