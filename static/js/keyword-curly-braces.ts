import { PARSER_FACTORIES, keywords } from "./lezer-parsers/language-packages";
import { traductionMap } from "./lezer-parsers/tokens";

function escapeLiteralBraces(text: string) {
    // The server expands keyword placeholders with Python's str.format().
    return text.replace(/[{}]/g, brace => brace + brace);
}

export function addCurlyBracesToCode(code: string, level: number, language: string = 'en') {
    const tree = PARSER_FACTORIES[level](language).parse(code);
    const placeholders = /\{\w+\}/g;
    let match;
    while ((match = placeholders.exec(code)) !== null) {
        const node = tree.resolveInner(match.index, 1);
        if (node.name !== 'Comment' && node.name !== 'String') return code;
    }

    const translations = traductionMap(language);
    let result = '';
    let cursor = 0;
    let previousKeyword: string | undefined;
    let previousStart = 0;

    tree.iterate({
        enter(node) {
            const name = node.type.name;
            const keyword = name === 'notIn' ? 'not_in' : name;
            if (!keywords.includes(keyword) || node.from < cursor || node.from === node.to) return;

            if (keyword === previousKeyword && /^[ \t]+$/.test(code.slice(cursor, node.from))) {
                // Multi-word translations usually have sibling tokens. Some, such as
                // Dutch "Niet waar", wrap the words in separate Expression nodes.
                const sibling = node.node.prevSibling;
                const translation = translations.get(keyword);
                const isTranslatedPhrase = translation?.includes(' ')
                    && new RegExp(`^(?:${translation.replace(/ /g, '[ \\t]+')})$`, 'u')
                        .test(code.slice(previousStart, node.to));
                if ((sibling?.name === name && sibling.to === cursor) || isTranslatedPhrase) {
                    cursor = node.to;
                    return;
                }
            }

            result += escapeLiteralBraces(code.slice(cursor, node.from)) + `{${keyword}}`;
            cursor = node.to;
            previousKeyword = keyword;
            previousStart = node.from;
        },
    });

    return result + escapeLiteralBraces(code.slice(cursor));
}

export function addCurlyBracesToKeyword(name: string, language?: string) {
    const lang = language || 'en';
    const TRADUCTION = traductionMap(lang);

    for (const [key, regexString] of TRADUCTION) {
        if ((new RegExp(`^(${regexString})$`, 'gu').test(name)) || name === key) {
            return `{${key}}`
        }
    }

    return name;
}