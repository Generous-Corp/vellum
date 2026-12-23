function failure(markdown, error) {
    return { ok: false, error, updatedMarkdown: markdown, previousValue: '', line: 0 };
}

const REGEXP_META_CHARACTERS = new Set(['\\', '^', '$', '.', '*', '+', '?', '(', ')', '[', ']', '{', '}', '|']);

function escapeRegExpLiteral(value) {
    return [...value].map((character) => REGEXP_META_CHARACTERS.has(character) ? `\\${character}` : character).join('');
}

function frontmatter(markdown) {
    if (!markdown.startsWith('---') || !/^---(?:\r?\n)/.test(markdown)) return null;
    const opening = markdown.match(/^---(?:\r?\n)/)[0].length;
    const match = /(?:^|\n)---[ \t]*(?:\r?\n|$)/.exec(markdown.slice(opening));
    if (!match) return null;
    return { yaml: markdown.slice(opening, opening + match.index).replace(/\r$/, ''), firstLine: 2 };
}

function stripComment(value) {
    const leading = value.match(/^\s*/)[0].length;
    const first = value[leading];
    let quote = first === '"' || first === "'" ? first : '';
    for (let i = 0; i < value.length; i += 1) {
        const ch = value[i];
        if (quote) {
            if (ch === quote && (quote !== '"' || value[i - 1] !== '\\')) quote = '';
        } else if (ch === '#' && (i === 0 || /\s/.test(value[i - 1]))) return value.slice(0, i).trimEnd();
    }
    return value.trimEnd();
}

function scalar(value) {
    const raw = stripComment(value).trim();
    if (!raw) return { value: undefined, quote: '' };
    if ((raw.startsWith('{') && raw.endsWith('}')) || (raw.startsWith('[') && raw.endsWith(']')) || /^[|>]/.test(raw)) {
        return { value: {}, quote: '' };
    }
    if (raw[0] === '"' && raw.at(-1) === '"') {
        try { return { value: JSON.parse(raw), quote: '"' }; } catch { throw new Error('invalid double-quoted scalar'); }
    }
    if (raw[0] === "'" && raw.at(-1) === "'") return { value: raw.slice(1, -1).replaceAll("''", "'"), quote: "'" };
    if (/^(?:true|false|null|~)$/.test(raw)) return { value: raw === 'true' ? true : raw === 'false' ? false : null, quote: '' };
    return { value: raw, quote: '' };
}

function parseYaml(yaml) {
    const root = { value: {}, indent: -1, entries: new Map() };
    const stack = [root];
    const lines = yaml.split(/\r?\n/);
    for (let index = 0; index < lines.length; index += 1) {
        const line = lines[index];
        if (!line.trim() || /^\s*#/.test(line)) continue;
        if (/^\t/.test(line)) throw new Error('tabs are not valid indentation');
        const match = /^( *)([^:#][^:]*):(.*)$/.exec(line);
        if (!match) throw new Error(`invalid YAML mapping at line ${index + 1}`);
        const indent = match[1].length;
        const key = match[2].trim();
        if (!key) throw new Error(`empty YAML key at line ${index + 1}`);
        while (stack.at(-1).indent >= indent) stack.pop();
        const parent = stack.at(-1);
        if (parent.entries.has(key)) throw new Error(`duplicate YAML key '${key}'`);
        const rest = match[3];
        const parsed = scalar(rest);
        if (/^[|>]/.test(rest.trim())) throw new Error('YAML block scalars are not supported');
        const entry = { key, line: index, indent, raw: rest, ...parsed };
        parent.entries.set(key, entry);
        if (parsed.value === undefined) {
            entry.value = {};
            entry.entries = new Map();
            stack.push(entry);
        }
    }
    return root;
}

function classifyTokenTweak(anchorId, propertyPath) {
    const classify = (path) => {
        if (typeof path !== 'string') return null;
        const parts = path.split('.');
        if (!['colors', 'spacing', 'rounded', 'typography'].includes(parts[0])) return null;
        if (parts[0] === 'typography') {
            if (parts.length !== 3 || !parts[1] || !parts[2]) return null;
            return { group: parts[0], name: parts[1], field: parts[2] };
        }
        if (parts.length !== 2 || !parts[1]) return null;
        return { group: parts[0], name: parts[1], field: '' };
    };
    return classify(propertyPath) ?? (typeof anchorId === 'string' && anchorId.startsWith('designtoken:')
        ? classify(anchorId.slice('designtoken:'.length)) : null);
}

function render(value, quote) {
    const text = String(value);
    if (quote === "'") return `'${text.replaceAll("'", "''")}'`;
    if (quote === '"') return JSON.stringify(text);
    return text;
}

function unsafePlainScalar(value) {
    return value.length === 0 || value !== value.trim() || /[\r\n]/.test(value)
        || /(?:^|\s)#/.test(value) || /:\s|:$/.test(value)
        || /^[\-?:](?:\s|$)/.test(value)
        || /^[%:,\[\]{}#&*!|>'"@`]/.test(value)
        || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(value)
        || /^(?:true|false|null|~)$/i.test(value);
}

/** Classify a Pulp DESIGN.md token path without inspecting the source file. */
export { classifyTokenTweak };
export const classify_token_tweak = classifyTokenTweak;

/** Rewrite one token scalar while preserving every other byte of DESIGN.md. */
export function lockTokenInDesignMd(markdown, targetOrAnchor, propertyPathOrValue, maybeValue) {
    if (typeof markdown !== 'string') return failure('', 'markdown must be a string');
    const target = typeof targetOrAnchor === 'object' && targetOrAnchor !== null
        ? targetOrAnchor : classifyTokenTweak(targetOrAnchor, propertyPathOrValue);
    const newValue = typeof targetOrAnchor === 'object' && targetOrAnchor !== null
        ? propertyPathOrValue : maybeValue;
    if (!target || typeof newValue !== 'string') return failure(markdown,
        `tweak (anchor="${targetOrAnchor ?? ''}", property="${propertyPathOrValue ?? ''}") is not a design token`);
    const fm = frontmatter(markdown);
    if (!fm) return failure(markdown, 'DESIGN.md has no YAML frontmatter');
    let root;
    try { root = parseYaml(fm.yaml); } catch (error) { return failure(markdown, `DESIGN.md frontmatter is not valid YAML: ${error.message}`); }
    const group = root.entries.get(target.group);
    if (!group || !group.entries) return failure(markdown, `DESIGN.md has no \`${target.group}\` token group`);
    const token = group.entries.get(target.name);
    if (!token || !token.entries && token.value === undefined) return failure(markdown, `token \`${target.group}.${target.name}\` not found in DESIGN.md`);
    const leaf = target.group === 'typography' ? token.entries?.get(target.field) : token;
    if (!leaf || leaf.value === undefined) return failure(markdown,
        `${target.group === 'typography' ? `typography field \`${target.name}.${target.field}\`` : `token \`${target.group}.${target.name}\``} not found in DESIGN.md`);
    if (typeof leaf.value === 'object' || leaf.value === null || typeof leaf.value === 'boolean') {
        return failure(markdown, `token \`${target.group}.${target.name}\` is not a scalar value`);
    }
    const allLines = markdown.split(/\n/);
    const absoluteLine = fm.firstLine + leaf.line;
    if (absoluteLine < 1 || absoluteLine > allLines.length) return failure(markdown, 'could not locate the token source line');
    const lineIndex = absoluteLine - 1;
    const hadCarriageReturn = allLines[lineIndex].endsWith('\r');
    const line = allLines[lineIndex].replace(/\r$/, '');
    const keyPattern = new RegExp(`^(\\s*)${escapeRegExpLiteral(leaf.key)}(\\s*):(\\s*)(.*)$`);
    const match = keyPattern.exec(line);
    if (!match) return failure(markdown, `could not unambiguously locate token \`${target.group}.${target.name}\` in DESIGN.md source`);
    const raw = stripComment(match[4]).trim();
    const rawQuote = raw[0] === '"' || raw[0] === "'" ? raw[0] : '';
    if (rawQuote === "'" && /[\r\n]/.test(newValue)) {
        return failure(markdown, 'single-quoted token values cannot contain newlines');
    }
    if (!rawQuote && (unsafePlainScalar(newValue) || newValue.startsWith('"') || newValue.startsWith("'"))) {
        return failure(markdown, 'unquoted token values cannot contain YAML syntax');
    }
    const prefix = `${match[1]}${leaf.key}${match[2]}:${match[3]}`;
    const rawOffset = match[4].indexOf(raw);
    const suffix = rawOffset < 0 ? '' : match[4].slice(rawOffset + raw.length);
    const updated = `${prefix}${render(newValue, rawQuote)}${suffix}`;
    allLines[lineIndex] = `${updated}${hadCarriageReturn ? '\r' : ''}`;
    return { ok: true, error: '', updatedMarkdown: allLines.join('\n'), previousValue: String(leaf.value), line: absoluteLine };
}

export const lock_token_in_designmd = lockTokenInDesignMd;
