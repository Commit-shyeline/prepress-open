// node tests/rule_levels.test.js — the words and counting behind the admin's "Ostrość" controls
// (prepress/static/rule-levels.js).
const assert = require( 'assert' );

const levels = require( '../prepress/static/rule-levels.js' );

// ── which rows a material overrides: valid levels only, '' and junk inherit ──
assert.deepStrictEqual( levels.ownRuleIds( { fonts: 'red', colour_mode: '', filename: 'purple', split: 'off' } ), [ 'fonts', 'split' ] );
assert.deepStrictEqual( levels.ownRuleIds( undefined ), [] );
assert.deepStrictEqual( levels.ownRuleIds( { constructor: 'red', toString: 'off' } ), [ 'constructor', 'toString' ] );

// ── the count on the summary line ──
assert.strictEqual( levels.ownCountLabel( 0 ), '(brak własnych)' );
assert.strictEqual( levels.ownCountLabel( 2 ), '(2 własne)' );

// ── the first option of a material's select names the shop's effective level ──
assert.strictEqual( levels.inheritLabel( 'amber' ), 'jak w sklepie: uwaga' );
assert.strictEqual( levels.inheritLabel( '' ), 'jak w sklepie: jak ocenia reguła' );
assert.strictEqual( levels.inheritLabel( undefined ), 'jak w sklepie: jak ocenia reguła' );
assert.strictEqual( levels.inheritLabel( 'purple' ), 'jak w sklepie: jak ocenia reguła' );

// ── grouping keeps the headings' order and the rules' order ──
assert.deepStrictEqual(
	levels.groupRuleIds( [ 'fonts', 'page_size', 'colour_mode', 'filename', 'split' ],
		{ fonts: 'file', page_size: 'size', colour_mode: 'colour', filename: 'name', split: 'size' },
		[ 'size', 'colour', 'file', 'name' ] ),
	[ { key: 'size', ids: [ 'page_size', 'split' ] }, { key: 'colour', ids: [ 'colour_mode' ] },
		{ key: 'file', ids: [ 'fonts' ] }, { key: 'name', ids: [ 'filename' ] } ] );

// ── "niezapisane": a row differs from the stored map, an absent key equals '' ──
assert.strictEqual( levels.isUnsaved( { fonts: 'red' }, {}, 'fonts' ), true );
assert.strictEqual( levels.isUnsaved( {}, { fonts: 'red' }, 'fonts' ), true );
assert.strictEqual( levels.isUnsaved( { fonts: 'red' }, { fonts: 'red' }, 'fonts' ), false );
assert.strictEqual( levels.isUnsaved( { fonts: '' }, {}, 'fonts' ), false );

// ── "Inaczej w": only materials that override this rule, in list order ──
const materials = [
	{ name: 'Folia', rule_levels: { fonts: 'red' } },
	{ name: 'Banner' },
	{ name: 'Mesh', rule_levels: { fonts: 'off', split: 'info' } },
];
assert.strictEqual( levels.otherwiseText( 'fonts', materials ), 'Inaczej w: Folia (błąd), Mesh (wyłączona)' );
assert.strictEqual( levels.otherwiseText( 'split', materials ), 'Inaczej w: Mesh (informacja)' );
assert.strictEqual( levels.otherwiseText( 'filename', materials ), '' );

// ── the sentences after a save and in the table ──
assert.strictEqual( levels.savedText( 'Folia', 2 ), 'Zapisano Folia: 2 własne ustawienia ostrości.' );
assert.strictEqual( levels.savedText( 'Folia', 0 ), 'Zapisano Folia.' );
assert.strictEqual( levels.tableNote( 3 ), ' · 3 własne ostrości' );
assert.strictEqual( levels.tableNote( 0 ), '' );

console.log( 'rule_levels: ok' );
