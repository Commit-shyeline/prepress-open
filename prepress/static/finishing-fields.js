/*
 * The tunnel a customer may add to a flag, as one shared control (tests/finishing_fields.test.js). The generator
 * and the checker both draw it from a material's `finishing.tunnel` ({ widths_mm, sides }) and post the same four
 * flat fields, tunnel_<side>_mm, that item.finishing_from_request reads; the admin uses the width parsing and the
 * table note.
 *
 * The tunnel is ADDED outside the typed size: the typed size stays the visible flag, the cut grows on the tunnel
 * sides (owner, 2026-11-19).
 */
( function ( root ) {
	const SIDES = [ 'left', 'top', 'right', 'bottom' ];
	const SIDE_LABELS = { left: 'Lewa', top: 'Góra', right: 'Prawa', bottom: 'Dół' };
	const NO_TUNNEL = 'bez tunelu';

	const fieldName = ( side ) => `tunnel_${ side }_mm`;
	const formatMm = ( value ) => String( Math.round( Number( value ) * 10 ) / 10 );

	/** The tunnel a material offers, or null when it offers none. */
	function offeredTunnel( material ) {
		const tunnel = ( ( material || {} ).finishing || {} ).tunnel || {};
		const widths = ( tunnel.widths_mm || [] ).map( Number ).filter( ( w ) => w > 0 );
		const sides = SIDES.filter( ( side ) => ( tunnel.sides || [] ).includes( side ) );
		return widths.length && sides.length ? { widths, sides } : null;
	}

	/** The fieldset's markup: one labelled select per offered side, "bez tunelu" first. '' when none is offered.
	 *  `chosen` is a finishing.tunnel map ({ left: 90 }), for prefilling a card. */
	function tunnelFieldsHtml( material, chosen ) {
		const offered = offeredTunnel( material );
		if ( ! offered ) {
			return '';
		}
		const picks = chosen || {};
		const selects = offered.sides.map( ( side ) => {
			const options = offered.widths.map( ( width ) => {
				const selected = Number( picks[ side ] ) === width ? ' selected' : '';
				return `<option value="${ formatMm( width ) }"${ selected }>${ formatMm( width ) } mm</option>`;
			} ).join( '' );
			return `<label>${ SIDE_LABELS[ side ] } <select class="pick" name="${ fieldName( side ) }">`
				+ `<option value="">${ NO_TUNNEL }</option>${ options }</select></label>`;
		} ).join( '' );
		return '<fieldset id="tunnelRow" class="tunnel"><legend>Tunel (dodawany poza rozmiar flagi)</legend>'
			+ `<div class="tunnel-sides">${ selects }</div>`
			+ '<p class="tunnel-cut" aria-live="polite"></p></fieldset>';
	}

	/** Draws the control into `container`; true when the material offers a tunnel. */
	function renderTunnelFields( container, material, chosen ) {
		const html = tunnelFieldsHtml( material, chosen );
		container.innerHTML = html;
		return html !== '';
	}

	/** The four request fields, always all four: '' is "bez tunelu", as is a side the material does not offer. */
	function readTunnelFields( container ) {
		const fields = {};
		SIDES.forEach( ( side ) => {
			const select = container && container.querySelector( `select[name="${ fieldName( side ) }"]` );
			fields[ fieldName( side ) ] = select ? select.value : '';
		} );
		return fields;
	}

	/** The visible flag of a stamped template: its cut minus the tunnel, per axis, for prefilling the size. */
	function visibleSize( expected ) {
		const [ width, height ] = expected.netto_mm;
		const sewn = expected.sewn_sides_mm || {};
		const eaten = ( side ) => Number( sewn[ side ] ) || 0;
		return [ width - eaten( 'left' ) - eaten( 'right' ), height - eaten( 'top' ) - eaten( 'bottom' ) ];
	}

	/** "Linia cięcia: 890 × 2590 mm" for a typed size plus the chosen fields; '' without a tunnel or a size. */
	function cutNote( widthMm, heightMm, fields ) {
		const add = ( side ) => Number( ( fields || {} )[ fieldName( side ) ] ) || 0;
		if ( ! ( widthMm > 0 && heightMm > 0 ) || SIDES.every( ( side ) => ! add( side ) ) ) {
			return '';
		}
		const cutWidth = widthMm + add( 'left' ) + add( 'right' );
		const cutHeight = heightMm + add( 'top' ) + add( 'bottom' );
		return `Linia cięcia: ${ formatMm( cutWidth ) } × ${ formatMm( cutHeight ) } mm`;
	}

	/** The admin's width list as typed ("50, 90", "50;90" or "50 90"). A part that is not a number is kept as typed,
	 *  so the server's refusal names it. */
	function parseWidthList( text ) {
		return String( text || '' ).split( /[,;\s]+/ ).filter( Boolean )
			.map( ( part ) => ( Number.isFinite( Number( part ) ) ? Number( part ) : part ) );
	}

	/** The tail added to a material's "Opis" cell in the admin table. */
	function tableNote( material ) {
		return offeredTunnel( material ) ? ' · tunel' : '';
	}

	const api = { SIDES, SIDE_LABELS, cutNote, offeredTunnel, parseWidthList, readTunnelFields,
		renderTunnelFields, tableNote, tunnelFieldsHtml, visibleSize };
	if ( typeof module !== 'undefined' && module.exports ) {
		module.exports = api;
	} else {
		root.PrepressFinishingFields = api;
	}
} )( typeof window !== 'undefined' ? window : globalThis );
