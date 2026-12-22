import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptDesignMd} from './design-md.js';

test('parses DESIGN.md frontmatter and preserves the body', () => {
  const result = adaptDesignMd('---\nname: Demo\ncolors: blue\n---\n# Demo');
  assert.equal(result.ok, true);
  assert.equal(result.payload.frontmatter.name, 'Demo');
  assert.equal(result.payload.body, '# Demo');
  assert.deepEqual(result.payload.tokenGroups, ['colors']);
});

test('requires a name and at least one supported token group', () => {
  assert.equal(adaptDesignMd('---\ncolors: blue\n---').ok, false);
  assert.equal(adaptDesignMd('---\nname: Demo\n---').ok, false);
});

test('rejects malformed or nested frontmatter', () => {
  assert.equal(adaptDesignMd('name: Demo\ncolors: blue').ok, false);
  assert.equal(adaptDesignMd('---\nname: Demo\nnot yaml\n---').ok, false);
});
