// node tests/finishing_fields.test.js — the shared tunnel control (prepress/static/finishing-fields.js).
const assert = require( 'assert' );

const fields = require( '../prepress/static/finishing-fields.js' );

const FLAG = { id: 'flag', finishing: { tunnel: { widths_mm: [ 50, 90 ], sides: [ 'top', 'left' ] } } };
const BANNER = { id: 'banner' };

// ── a material without a tunnel renders nothing ──
assert.strictEqual( fields.tunnelFieldsHtml( BANNER ), '' );
assert.strictEqual( fields.tunnelFieldsHtml( { finishing: { tunnel: { widths_mm: [], sides: [ 'left' ] } } } ), '' );
assert.strictEqual( fields.offeredTunnel( undefined ), null );

// ── one labelled select per offered side, in SAFE_SIDES order, "bez tunelu" first ──
const html = fields.tunnelFieldsHtml( FLAG );
const selects = html.match( /<select[^>]*name="([^"]+)"/g ).map( ( tag ) => tag.match( /name="([^"]+)"/ )[ 1 ] );
assert.deepStrictEqual( selects, [ 'tunnel_left_mm', 'tunnel_top_mm' ] );
assert.ok( html.includes( '<label>Lewa <select' ), 'each select sits in its visible label' );
assert.ok( html.includes( '<legend>Tunel (dodawany poza rozmiar flagi)</legend>' ) );
assert.ok( html.includes( 'aria-live="polite"' ) );
const firstOptions = html.split( '<select' ).slice( 1 ).map( ( part ) => part.match( /<option value="([^"]*)">([^<]*)</ ) );
firstOptions.forEach( ( match ) => assert.deepStrictEqual( [ match[ 1 ], match[ 2 ] ], [ '', 'bez tunelu' ] ) );

// ── a chosen width is preselected ──
assert.ok( fields.tunnelFieldsHtml( FLAG, { left: 90 } ).includes( '<option value="90" selected>90 mm</option>' ) );

// ── read-back always gives the four fields; a missing select is "bez tunelu" ──
const fakeContainer = {
	querySelector: ( selector ) => ( {
		'select[name="tunnel_left_mm"]': { value: '90' },
		'select[name="tunnel_top_mm"]': { value: '' },
	}[ selector ] || null ),
};
assert.deepStrictEqual( fields.readTunnelFields( fakeContainer ),
	{ tunnel_left_mm: '90', tunnel_top_mm: '', tunnel_right_mm: '', tunnel_bottom_mm: '' } );
assert.deepStrictEqual( fields.readTunnelFields( null ),
	{ tunnel_left_mm: '', tunnel_top_mm: '', tunnel_right_mm: '', tunnel_bottom_mm: '' } );

// ── render writes the markup and says whether there is a row ──
const target = { innerHTML: 'old' };
assert.strictEqual( fields.renderTunnelFields( target, BANNER ), false );
assert.strictEqual( target.innerHTML, '' );
assert.strictEqual( fields.renderTunnelFields( target, FLAG ), true );

// ── the visible flag of a stamped template = cut minus tunnel ──
assert.deepStrictEqual( fields.visibleSize( { netto_mm: [ 890, 2590 ], sewn_sides_mm: { left: 90, top: 90, right: 0, bottom: 0 } } ),
	[ 800, 2500 ] );
assert.deepStrictEqual( fields.visibleSize( { netto_mm: [ 800, 2500 ] } ), [ 800, 2500 ] );

// ── the cut note ──
assert.strictEqual( fields.cutNote( 800, 2500, { tunnel_left_mm: '90', tunnel_top_mm: '90' } ), 'Linia cięcia: 890 × 2590 mm' );
assert.strictEqual( fields.cutNote( 800, 2500, { tunnel_left_mm: '' } ), '' );
assert.strictEqual( fields.cutNote( 0, 2500, { tunnel_left_mm: '90' } ), '' );

// ── the admin's width list and table note ──
assert.deepStrictEqual( fields.parseWidthList( '50, 90' ), [ 50, 90 ] );
assert.deepStrictEqual( fields.parseWidthList( '50;90 120' ), [ 50, 90, 120 ] );
assert.deepStrictEqual( fields.parseWidthList( '50, abc' ), [ 50, 'abc' ] );
assert.deepStrictEqual( fields.parseWidthList( '' ), [] );
assert.strictEqual( fields.tableNote( FLAG ), ' · tunel' );
assert.strictEqual( fields.tableNote( BANNER ), '' );

console.log( 'finishing_fields: ok' );
