import assert from 'node:assert/strict';
import test from 'node:test';

import { classifyTokenTweak, lockTokenInDesignMd } from '../src/token-lock.js';
import { classifyTokenTweak as publicClassifyTokenTweak, lockTokenInDesignMd as publicLockTokenInDesignMd } from '../src/index.js';

const fixture = `---
name: Synthwave
colors:
  primary: "#855300"   # the brand orange
  secondary: "#0058be"
spacing:
  md: 24px
rounded:
  lg: 1rem
typography:
  body-md:
    fontFamily: Inter
    fontSize: 16px
---

## Brand & Style

Primary is \`#855300\`.\n`;

test('exports token lock adapters from the package entry point', () => {
    assert.equal(publicClassifyTokenTweak, classifyTokenTweak);
    assert.equal(publicLockTokenInDesignMd, lockTokenInDesignMd);
});

test('classifies canonical token paths and token anchors', () => {
    assert.deepEqual(classifyTokenTweak('', 'colors.primary'), { group: 'colors', name: 'primary', field: '' });
    assert.deepEqual(classifyTokenTweak('designtoken:typography.body-md.fontSize', 'paint.color'), {
        group: 'typography', name: 'body-md', field: 'fontSize',
    });
    assert.equal(classifyTokenTweak('anchor:abc', 'paint.color'), null);
    assert.equal(classifyTokenTweak('', 'colors.primary.alpha'), null);
});

test('rewrites one quoted scalar and preserves comments and prose', () => {
    const result = lockTokenInDesignMd(fixture, 'designtoken:colors.primary', 'colors.primary', '#5a5a5a');
    assert.equal(result.ok, true);
    assert.equal(result.previousValue, '#855300');
    assert.equal(result.line, 4);
    assert.match(result.updatedMarkdown, /primary: "#5a5a5a"   # the brand orange/);
    assert.match(result.updatedMarkdown, /Primary is `#855300`\./);
    const restored = lockTokenInDesignMd(result.updatedMarkdown, '', 'colors.primary', '#855300');
    assert.equal(restored.updatedMarkdown, fixture);
});

test('rewrites nested typography fields and keeps scalar spelling', () => {
    const result = lockTokenInDesignMd(fixture, '', 'typography.body-md.fontSize', '18px');
    assert.equal(result.ok, true);
    assert.match(result.updatedMarkdown, /fontSize: 18px/);
    assert.doesNotMatch(result.updatedMarkdown, /fontSize: "18px"/);
});

test('fails closed for missing frontmatter, missing token, and nested values', () => {
    const noFrontmatter = lockTokenInDesignMd('# prose', '', 'colors.primary', '#000');
    assert.equal(noFrontmatter.ok, false);
    assert.equal(noFrontmatter.updatedMarkdown, '# prose');
    const missing = lockTokenInDesignMd(fixture, '', 'colors.missing', '#000');
    assert.equal(missing.ok, false);
    assert.equal(missing.updatedMarkdown, fixture);
    const nested = lockTokenInDesignMd('---\ncolors:\n  brand:\n    500: "#f00"\n---\n', '', 'colors.brand', '#0f0');
    assert.equal(nested.ok, false);
    assert.match(nested.error, /not a scalar/);
});

test('preserves single-quoted values and escapes apostrophes', () => {
    const md = "---\ncolors:\n  primary: 'Bob''s preset'\n---\n";
    const result = lockTokenInDesignMd(md, '', 'colors.primary', "Alice's patch");
    assert.equal(result.ok, true);
    assert.match(result.updatedMarkdown, /primary: 'Alice''s patch'/);
});

test('preserves CRLF on the rewritten source line', () => {
    const md = '---\r\nspacing:\r\n  md: 24px\r\n---\r\n';
    const result = lockTokenInDesignMd(md, '', 'spacing.md', '18px');
    assert.equal(result.ok, true);
    assert.equal(result.updatedMarkdown, '---\r\nspacing:\r\n  md: 18px\r\n---\r\n');
});

test('rejects YAML syntax in unquoted replacements', () => {
    for (const value of ['bad\nnext: line', 'bad # comment', '24px:', '"quoted"', "'quoted'"]) {
        const result = lockTokenInDesignMd(fixture, '', 'spacing.md', value);
        assert.equal(result.ok, false);
        assert.equal(result.updatedMarkdown, fixture);
    }
});

test('rejects multiline replacements for single-quoted values', () => {
    const md = "---\ncolors:\n  primary: 'red'\n---\n";
    const result = lockTokenInDesignMd(md, '', 'colors.primary', 'blue\n---\nother: value');
    assert.equal(result.ok, false);
    assert.equal(result.updatedMarkdown, md);
});

test('rejects an unquoted named color replacement that YAML would parse as a comment', () => {
    const md = '---\ncolors:\n  primary: red\n---\n';
    const result = lockTokenInDesignMd(md, '', 'colors.primary', '#abcdef');
    assert.equal(result.ok, false);
    assert.equal(result.updatedMarkdown, md);
});

test('rejects flow collections instead of rewriting them as scalars', () => {
    for (const value of ['{light: red, dark: blue}', '[red, blue]']) {
        const md = `---\ncolors:\n  brand: ${value}\n---\n`;
        const result = lockTokenInDesignMd(md, '', 'colors.brand', '#abcdef');
        assert.equal(result.ok, false);
        assert.equal(result.updatedMarkdown, md);
    }
});

test('rejects block scalar headers instead of rewriting only the header', () => {
    for (const header of ['|', '|+2', '>-']) {
        const md = `---\ncolors:\n  brand: ${header}\n    shade: red\n---\n`;
        const result = lockTokenInDesignMd(md, '', 'colors.brand', '#abcdef');
        assert.equal(result.ok, false);
        assert.equal(result.updatedMarkdown, md);
    }
});

test('rejects token-looking mappings inside unrelated block scalar content', () => {
    const md = '---\ndescription: |\n  colors:\n    primary: red\ncolors:\n  other: blue\n---\n';
    const result = lockTokenInDesignMd(md, '', 'colors.primary', '#abcdef');
    assert.equal(result.ok, false);
    assert.equal(result.updatedMarkdown, md);
});

test('preserves comments after apostrophes in plain scalars', () => {
    const md = "---\ncolors:\n  primary: Bob's Font # keep this comment\n---\n";
    const result = lockTokenInDesignMd(md, '', 'colors.primary', 'Alice');
    assert.equal(result.ok, true);
    assert.match(result.updatedMarkdown, /primary: Alice # keep this comment/);
});

test('rejects all reserved YAML indicators in unquoted replacements', () => {
    for (const value of ['%invalid', ',invalid', ']invalid', '}invalid', '\u0001invalid']) {
        const result = lockTokenInDesignMd(fixture, '', 'spacing.md', value);
        assert.equal(result.ok, false, `accepted invalid scalar ${JSON.stringify(value)}`);
        assert.equal(result.updatedMarkdown, fixture);
    }
});

test('escapes regex metacharacters in token keys before locating the source line', () => {
    for (const key of ['a(', 'a[', 'a$', 'a\\']) {
        const md = `---\ncolors:\n  ${key}: "#123456"\n---\n`;
        const result = lockTokenInDesignMd(md, '', `colors.${key}`, '#abcdef');
        assert.equal(result.ok, true, `failed to rewrite token key ${key}`);
        assert.ok(result.updatedMarkdown.includes(`  ${key}: "#abcdef"`));
    }
});
