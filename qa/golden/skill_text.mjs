import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {promptError} from '../../src/spl/personal/console/local/skills.js';
for(const [text,allowed] of JSON.parse(readFileSync(new URL('../../tests/personal/skill_text.json',import.meta.url))))
 assert.equal(!promptError(text,1024),allowed);
assert.ok(promptError('Ж',1));
assert.ok(promptError(String.fromCharCode(0xd800),10));
