// node tests/batch_pages.test.js — the page rows, pending line and report rows of a batch check
// (prepress/static/batch-pages.js).
const assert = require( 'assert' );

const pages = require( '../prepress/static/batch-pages.js' );

const judged = ( levels ) => ( {
	recognised: true, bare_template: false,
	material: { name: 'Banner' }, expected: { netto_mm: [ 1000, 2999.6 ] },
	checks: levels.map( ( level, i ) => ( { level, code: `check.x${ i }`, title: `T${ i }`, detail: `D${ i }` } ) ),
} );

// ── the subject line names material and finished size ──
assert.strictEqual( pages.subjectLine( judged( [] ) ), 'Banner · 1000×3000 mm' );
assert.strictEqual( pages.subjectLine( { expected: { label: 'Flaga' } } ), 'Flaga' );

// ── a row per state ──
assert.deepStrictEqual( pages.pageRow( undefined, true ), { dot: 'wait', detail: 'sprawdzamy…' } );
assert.deepStrictEqual( pages.pageRow( undefined, false ), { dot: 'ask', detail: 'kliknij, żeby sprawdzić' } );
assert.deepStrictEqual( pages.pageRow( { status: 400, error: 'Podaj oba wymiary.' } ), { dot: 'ask', detail: 'Podaj oba wymiary.' } );
assert.strictEqual( pages.pageRow( { recognised: false, candidates: [ { token: 'a' } ] } ).detail, 'wybierz szablon' );
assert.strictEqual( pages.pageRow( { recognised: false, candidates: [] } ).detail, 'podaj materiał i rozmiar' );
assert.strictEqual( pages.pageRow( { recognised: true, bare_template: true, checks: [] } ).detail, 'czysty szablon' );
assert.deepStrictEqual( pages.pageRow( judged( [ 'green', 'amber', 'red' ] ) ), { dot: 'red', detail: 'Banner · 1000×3000 mm' } );
assert.strictEqual( pages.pageRow( judged( [ 'green', 'amber', 'info' ] ) ).dot, 'amber' );
assert.strictEqual( pages.pageRow( judged( [ 'green', 'info' ] ) ).dot, 'green' );

// ── the accessible name says the colour ──
assert.strictEqual( pages.spokenLabel( 2, { dot: 'red', detail: 'Banner' } ), 'Strona 3: błędy, Banner' );
assert.strictEqual( pages.spokenLabel( 0, { dot: 'ask', detail: 'wybierz szablon' } ), 'Strona 1: wybierz szablon' );

// ── an incomplete order never paints green ──
assert.strictEqual( pages.combinedDot( 'incomplete' ), 'amber' );
assert.strictEqual( pages.combinedDot( 'red' ), 'red' );
assert.strictEqual( pages.combinedDot( 'green' ), 'green' );

assert.strictEqual( pages.pendingText( 7, 12 ), 'Sprawdzamy strony… (7 z 12)' );

// ── report rows: a header per page, then only its red and amber findings ──
const rows = pages.reportRows( [ judged( [ 'green', 'amber' ] ), { recognised: false, candidates: [ {} ] } ], 3 );
assert.deepStrictEqual( rows, [
	{ level: 'info', title: 'Strona 1 — Banner · 1000×3000 mm', detail: '' },
	{ level: 'amber', title: 'T1', detail: 'D1', fix: '' },
	{ level: 'info', title: 'Strona 2 — bez oceny: wybierz szablon', detail: '' },
	{ level: 'info', title: 'Strona 3 — bez oceny: nie sprawdzona', detail: '' },
] );

console.log( 'batch_pages: ok' );
