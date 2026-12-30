// node tests/cloth_edges.test.js — the points a flag's edges are drawn with, and the mast its cloth hangs on.
const assert = require( 'assert' );

( async () => {
	const { withoutLongGaps, mastLine } = await import( '../prepress/static/cloth-edges.js' );

	const edge = withoutLongGaps( [ [ 0, 0 ], [ 0, 3727 ], [ 5, 3727 ] ], 50 );
	const gaps = edge.slice( 1 ).map( ( [ x, y ], i ) => Math.hypot( x - edge[ i ][ 0 ], y - edge[ i ][ 1 ] ) );
	assert.ok( Math.max( ...gaps ) <= 50, 'a straight 3.7 m edge can bend' );
	assert.deepStrictEqual( [ edge[ 0 ], edge.at( -1 ) ], [ [ 0, 0 ], [ 5, 3727 ] ], 'the ends stay' );
	assert.ok( edge.some( ( [ x, y ] ) => x === 0 && Math.abs( y - 3727 ) < 1e-9 ), 'the corner stays' );
	assert.deepStrictEqual( withoutLongGaps( [ [ 0, 0 ], [ 3, 4 ] ], 50 ), [ [ 0, 0 ], [ 3, 4 ] ], 'a short path is untouched' );

	// Straight up for 2000, then a quarter circle of 800 to the tip: a feather flag's mast.
	const shoulder = Array.from( { length: 200 }, ( _, i ) => {
		const turn = ( i + 1 ) / 200 * Math.PI / 2;
		return [ 800 - 800 * Math.cos( turn ), 2000 + 800 * Math.sin( turn ) ];
	} );
	const path = [ [ 0, -300 ], [ 0, 0 ], [ 0, 2000 ], ...shoulder ];
	const mast = mastLine( path, { x0: 0, x1: 800, y0: 0, y1: 2800 } );
	for ( const [ x, y ] of path.slice( 1 ) ) {
		const off = Math.min( Math.abs( x - mast.xAt( y ) ), Math.abs( y - mast.yAt( x ) ) );
		assert.ok( off < 3, `the cloth on the mast is held there: ${ off } at ${ x }, ${ y }` );
	}
	assert.strictEqual( mast.xAt( 1000 ), 0 );
	assert.ok( 700 - mast.xAt( 1000 ) > 600 && mast.yAt( 700 ) - 1000 > 1500, 'the free side is far from the mast' );
	console.log( 'OK — cloth edges' );
} )().catch( ( error ) => { console.error( error ); process.exit( 1 ); } );
