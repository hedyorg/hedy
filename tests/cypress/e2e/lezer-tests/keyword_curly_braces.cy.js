import { addCurlyBracesToCode, addCurlyBracesToKeyword } from '../../../../static/js/keyword-curly-braces'


describe('Adds curly braces around keywords, mainting the original code as much as possible', () => {
    describe('Level 1 tests', () => {
        it('print, ask and echo should work correctly', () => {
            const code = 'print hello world\nask what is your name\necho your name is'
            const expected = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'en')

            expect(expected).to.equal(generatedCode)
        })

        it('print, ask and echo should work correctly in Spanish', () => {
            const code = 'imprimir hello world\npreguntar what is your name\neco your name is'
            const expected = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'es')

            expect(expected).to.equal(generatedCode)
        })

        it('Code containing errors should still be added correctly', () => {
            const code = 'print hello world\nthis should be the same'
            const expected = '{print} hello world\nthis should be the same'
            const generatedCode = addCurlyBracesToCode(code, 1, 'en')

            expect(expected).to.equal(generatedCode)
        })

        it('Code containing errors should still be added correctly in Spanish', () => {
            const code = 'imprimir hello world\nthis should be the same'
            const expected = '{print} hello world\nthis should be the same'
            const generatedCode = addCurlyBracesToCode(code, 1, 'es')

            expect(expected).to.equal(generatedCode)
        })

        it('print, ask and echo should work correctly in French', () => {
            const code = 'affiche hello world\ndemande what is your name\nréponds your name is'
            const expected = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'fr')

            expect(expected).to.equal(generatedCode)
        })

        it('print, ask and echo should work correctly in Dutch', () => {
            const code = 'print hello world\nvraag what is your name\necho your name is'
            const expected = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'nl')

            expect(expected).to.equal(generatedCode)
        })

        it('print, ask and echo should work correctly in Arabic', () => {
            const code = 'قول hello world\nاسأل what is your name\nردد your name is'
            const expected = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'ar')

            expect(expected).to.equal(generatedCode)
        })

        it('code already containing curly braces should remain unchanged', () => {
            const code = '{print} hello world\n{ask} what is your name\n{echo} your name is'
            const generatedCode = addCurlyBracesToCode(code, 1, 'en')

            expect(generatedCode).to.equal(code)
        })
    })

    describe('Level 3 tests', () => {
        it('add ... to command', () => {
            const code = `añadir gusta a animales`;
            const expected = `{add} gusta {to_list} animales`;
            const generatedCode = addCurlyBracesToCode(code, 3, 'es');

            expect(expected).to.equal(generatedCode);
        })
    })

    describe('Level 9 tests', () => {
        it('Spaces are maintained', () => {
            const code = `name = ask 'What is your name?'\nif name is Hedy\n    print 'Welcome Hedy'\n    print 'You can play on your computer!'`
            const expected = `name = {ask} 'What is your name?'\n{if} name {is} Hedy\n    {print} 'Welcome Hedy'\n    {print} 'You can play on your computer!'`
            const generatedCode = addCurlyBracesToCode(code, 9, 'en')

            expect(expected).equal(generatedCode)
        })

        it('Not in should be reduced to just one keyword', () => {
            const code = `if 1 not in list`
            const expected = `{if} 1 {not_in} list`
            const generatedCode = addCurlyBracesToCode(code, 9, 'en')

            expect(expected).equal(generatedCode)
        })
    })

    describe('Level 12 tests', () => {
        it('Spaces inside calculations should be maintained', () => {
            const code = `print 2.5 + 2.5 + 3 +4*3`
            const expected = `{print} 2.5 + 2.5 + 3 +4*3`
            const generatedCode = addCurlyBracesToCode(code, 12, 'en')

            expect(expected).equal(generatedCode)
        })
    })

    describe('Comments in teacher adventure code', () => {
        it('preserves whole-line and indented comments and their positions', () => {
            const code = "# Before\nif name is Hedy\n    # Explain the next command\n    print 'Hello'\n# After";
            const expected = "# Before\n{if} name {is} Hedy\n    # Explain the next command\n    {print} 'Hello'\n# After";

            expect(addCurlyBracesToCode(code, 9, 'en')).to.equal(expected);
        });

        it('preserves inline comments without treating hashes in strings as comments', () => {
            const code = "print 'a # sign'  # explanation\nprint 'done'";
            const expected = "{print} 'a # sign'  # explanation\n{print} 'done'";

            expect(addCurlyBracesToCode(code, 12, 'en')).to.equal(expected);
        });

        it('preserves comments while formatting translated and multi-word keywords', () => {
            const translated = '# Saludo\nimprimir hola';
            const multiWord = 'if 1 not in list # explanation';

            expect(addCurlyBracesToCode(translated, 1, 'es')).to.equal('# Saludo\n{print} hola');
            expect(addCurlyBracesToCode(multiWord, 9, 'en')).to.equal('{if} 1 {not_in} list # explanation');
        });
    });

    describe('Preserves source outside keyword spans', () => {
        it('keeps a translated boolean together without merging separate values', () => {
            expect(addCurlyBracesToCode('a is Niet waar', 13, 'nl')).to.equal('a {is} {False}');
            expect(addCurlyBracesToCode('a is E vërtetë', 13, 'sq')).to.equal('a {is} {True}');
            expect(addCurlyBracesToCode('print True True', 13, 'en')).to.equal('{print} {True} {True}');
        });

        it('escapes literal braces so keyword substitution preserves them', () => {
            const code = "# Keep {word} and }\nprint '{print}' # keep {";
            const expected = "# Keep {{word}} and }}\n{print} '{{print}}' # keep {{";

            expect(addCurlyBracesToCode(code, 12, 'en')).to.equal(expected);
        });


        it('keeps punctuation, CRLF and trailing whitespace', () => {
            const code = 'print Hello!  \r\n\r\nprint Goodbye?  ';
            const expected = '{print} Hello!  \r\n\r\n{print} Goodbye?  ';

            expect(addCurlyBracesToCode(code, 2, 'en')).to.equal(expected);
        });

        it('keeps punctuation in a partially parsed range expression', () => {
            const code = 'for i in range(3):\n  print i';
            const expected = '{for} i {in} {range}(3):\n  {print} i';

            expect(addCurlyBracesToCode(code, 14, 'en')).to.equal(expected);
        });

        it('formats the level 13–16 notIn token as not_in', () => {
            const code = "if 1 not in items\n\tprint 'not in' # keep this";
            const expected = "{if} 1 {not_in} items\n\t{print} 'not in' # keep this";

            for (const level of [13, 14, 15, 16]) {
                expect(addCurlyBracesToCode(code, level, 'en')).to.equal(expected);
            }
            expect(addCurlyBracesToCode('si 1 no en lista', 13, 'es')).to.equal('{if} 1 {not_in} lista');
        });
    });

    describe('Inline keyword tests', () => {
        it('wraps multi-word keyword not in', () => {
            const generatedKeyword = addCurlyBracesToKeyword('not in', 'en');

            expect(generatedKeyword).to.equal('{not_in}');
        })

        it('wraps direct keyword key not_in', () => {
            const generatedKeyword = addCurlyBracesToKeyword('not_in', 'en');

            expect(generatedKeyword).to.equal('{not_in}');
        })

        it('leaves unknown inline text unchanged', () => {
            const generatedKeyword = addCurlyBracesToKeyword('totally_unknown_keyword', 'en');

            expect(generatedKeyword).to.equal('totally_unknown_keyword');
        })

        it('wraps translated print keyword in Spanish', () => {
            const generatedKeyword = addCurlyBracesToKeyword('imprimir', 'es');

            expect(generatedKeyword).to.equal('{print}');
        })

        it('wraps translated ask keyword in French', () => {
            const generatedKeyword = addCurlyBracesToKeyword('demande', 'fr');

            expect(generatedKeyword).to.equal('{ask}');
        })

        it('wraps translated ask keyword in Dutch', () => {
            const generatedKeyword = addCurlyBracesToKeyword('vraag', 'nl');

            expect(generatedKeyword).to.equal('{ask}');
        })

        it('wraps translated print keyword in Arabic', () => {
            const generatedKeyword = addCurlyBracesToKeyword('قول', 'ar');

            expect(generatedKeyword).to.equal('{print}');
        })
    })
})