// node tests/scene_views.test.js — which views „Pobierz obraz (PNG)" composes (prepress/static/scene-views.js).
const assert = require( 'assert' );

( async () => {
	const { viewsFor } = await import( '../prepress/static/scene-views.js' );
	const captions = ( views ) => views.map( ( [ , caption ] ) => caption );
	assert.deepStrictEqual( captions( viewsFor( 'sheet', false ) ), [ 'Przód', 'Prawa strona', 'Tył', 'Lewa strona' ] );
	assert.deepStrictEqual( captions( viewsFor( 'sheet', true ) ), [ 'Przód', 'Prawa strona', 'Tył', 'Lewa strona' ],
		'an all-round product is four sides whether or not it wears a back print' );
	assert.deepStrictEqual( captions( viewsFor( 'flat', true ) ), [ 'Przód', 'Tył' ] );
	assert.deepStrictEqual( viewsFor( '', false ), [ [ 35, '' ] ], 'one-sided: one three-quarter view, no caption' );
	assert.strictEqual( viewsFor( 'sheet', false )[ 2 ][ 0 ] - viewsFor( 'sheet', false )[ 0 ][ 0 ], 180, 'Tył faces Przód' );
	const { downloadViews } = await import( '../prepress/static/scene-views.js' );
	const drawn = [];
	const context = new Proxy( {}, { get: ( kept, key ) => kept[ key ] ?? ( key === 'measureText' ? () => ( { width: 10 } )
		: ( ...args ) => { if ( key === 'drawImage' ) drawn.push( args.slice( 1 ) ); } ), set: ( kept, key, value ) => { kept[ key ] = value; return true; } } );
	const picture = { getContext: () => context, toBlob: () => {} };
	globalThis.document = { createElement: () => picture };
	const screen = { width: 334, height: 990 };        // a narrow side frame
	const spot = () => ( { clone: () => ( {} ), copy: () => {} } );
	const camera = { position: spot(), quaternion: spot(), aspect: 334 / 990, updateProjectionMatrix() {} };
	const aspects = [];
	downloadViews( { camera, controls: { target: spot() }, views: viewsFor( '', true ), name: 'x', tile: [ 1400, 2800 ],
		renderer: { domElement: screen, getPixelRatio: () => 1, setPixelRatio() {}, setSize( w, h ) { screen.width = w; screen.height = h; } },
		aim: ( yaw, aspect ) => aspects.push( aspect ), render() {} } );
	assert.strictEqual( picture.width, 2800, 'the picture is sized by the tile, not by the frame on screen' );
	assert.deepStrictEqual( drawn, [ [ 0, 0, 1400, 2800 ], [ 1400, 0, 1400, 2800 ] ], 'front and back side by side' );
	assert.deepStrictEqual( aspects, [ 0.5, 0.5 ] );
	assert.deepStrictEqual( [ screen.width, screen.height, camera.aspect ], [ 334, 990, 334 / 990 ], 'the frame on screen is put back' );
	console.log( 'OK — scene views: 1 / 2 / 4 by kind and back print' );
} )().catch( ( error ) => { console.error( error ); process.exit( 1 ); } );
