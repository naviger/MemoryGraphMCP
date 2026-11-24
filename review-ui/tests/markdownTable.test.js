import assert from 'node:assert/strict';
import test from 'node:test';
import { tabDelimitedTable } from '../src/markdownTable.js';

test('converts pasted rows with a header and pads missing cells', () => {
  assert.equal(tabDelimitedTable('Name\tOwner\r\nService\tTeam\r\nDocs\r\n'),
    '| Name | Owner |\n| --- | --- |\n| Service | Team |\n| Docs |  |');
});

test('escapes pipes and preserves a trailing empty column', () => {
  assert.equal(tabDelimitedTable('Path\tType\nA\\B|C\t'),
    '| Path | Type |\n| --- | --- |\n| A\\\\B\\|C |  |');
});

test('leaves selections without tab delimiters alone', () => {
  assert.equal(tabDelimitedTable('A regular paragraph'), null);
  assert.equal(tabDelimitedTable(''), null);
});
