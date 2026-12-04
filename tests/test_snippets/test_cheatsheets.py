from tests.Tester import HedyTester
from . import snippet_tester

snippets = snippet_tester.collect_cheatsheet_snippets()

HedyTester.translate_keywords_in_snippets(snippets)

# lang = 'zh_hans' #useful if you want to test just 1 language
lang = 'en'
level = None
snippets = snippet_tester.filter_snippets(snippets, lang=lang, level=level)

snippet_tester.create_language_test_classes(
    globals(), 'TestsCheatsheetPrograms', 'test_cheatsheets_programs', snippets
)
