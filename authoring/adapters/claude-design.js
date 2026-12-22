function isTagNameBoundary(character) {
  return character === undefined || character === '>' || /\s/.test(character);
}

function findTagEnd(source, start) {
  let quote;
  for (let index = start; index < source.length; index += 1) {
    const character = source[index];
    if (quote) {
      if (character === quote) quote = undefined;
    } else if (character === '"' || character === "'") {
      quote = character;
    } else if (character === '>') {
      return index;
    }
  }
  return -1;
}

function scriptTags(source) {
  const lower = source.toLowerCase();
  const tags = [];
  let cursor = 0;

  while (cursor < source.length) {
    const start = lower.indexOf('<script', cursor);
    if (start < 0) break;
    if (!isTagNameBoundary(source[start + 7])) {
      cursor = start + 7;
      continue;
    }
    const openEnd = findTagEnd(source, start + 7);
    if (openEnd < 0) {
      cursor = start + 7;
      continue;
    }

    const closingTag = (() => {
      let candidate = lower.indexOf('</script', openEnd + 1);
      while (candidate >= 0) {
        if (isTagNameBoundary(source[candidate + 8])) {
          const end = findTagEnd(source, candidate + 8);
          if (end >= 0) return {start: candidate, end};
        }
        candidate = lower.indexOf('</script', candidate + 8);
      }
      return undefined;
    })();
    if (!closingTag) {
      cursor = start + 7;
      continue;
    }

    tags.push({
      attrs: source.slice(start + 7, openEnd),
      body: source.slice(openEnd + 1, closingTag.start),
    });
    cursor = closingTag.end + 1;
  }
  return tags;
}

function rootTag(source) {
  let cursor = 0;
  while (cursor < source.length) {
    const start = source.indexOf('<', cursor);
    if (start < 0 || source[start + 1] === '/' || source[start + 1] === '!' || source[start + 1] === '?') break;
    let nameEnd = start + 1;
    while (nameEnd < source.length && /[A-Za-z0-9-]/.test(source[nameEnd])) nameEnd += 1;
    if (nameEnd === start + 1) {
      cursor = start + 1;
      continue;
    }
    const openEnd = findTagEnd(source, nameEnd);
    if (openEnd < 0) break;
    const attrs = source.slice(nameEnd, openEnd);
    if (/\bid\s*=\s*["']root["']/i.test(attrs)) return source.slice(start + 1, nameEnd).toLowerCase();
    cursor = openEnd + 1;
  }
  return 'div';
}

function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

function scriptTypes(source) {
  return scriptTags(source)
    .map(tag => tag.attrs.match(/\btype\s*=\s*["']([^"']+)["']/i)?.[1]?.trim().toLowerCase())
    .filter(Boolean);
}

export function adaptClaudeDesign(input) {
  const source = sourceText(input);
  const types = scriptTypes(source);
  if (!types.includes('__bundler/template')) {
    return {ok: false, code: 'invalid-claude-design'};
  }
  const root = rootTag(source);
  return {
    ok: true,
    source: 'claude',
    formatVersion: '2024.10',
    parserVersion: '2.1',
    payload: {
      html: source,
      bundled: true,
      hasManifest: types.includes('__bundler/manifest'),
      rootTag: root,
      scriptTypes: types,
    },
  };
}

export default adaptClaudeDesign;
