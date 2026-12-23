/*
 * The words behind a multi-page file's page rows on the check page (sprawdz.html), as pure functions so Node
 * tests them (tests/batch_pages.test.js). A PAGE is one page's answer from /api/check (`pages=all` or a single
 * page): `recognised`, `checks`, `bare_template`, `candidates`, `error`… — or undefined while not judged yet.
 */
( function ( root ) {
	const SPOKEN_LEVEL = { red: 'błędy', amber: 'uwagi', green: 'bez uwag' };

	/** „Banner frontlit · 1000×3000 mm": the material and the finished size a page was judged against. */
	function subjectLine( page ) {
		const expected = page.expected || {};
		const what = ( page.material && page.material.name ) || expected.label || '';
		const size = expected.netto_mm
			? `${ Math.round( expected.netto_mm[ 0 ] ) }×${ Math.round( expected.netto_mm[ 1 ] ) } mm` : '';
		return [ what, size ].filter( Boolean ).join( ' · ' );
	}

	/** One page row: its dot (`green|amber|red|wait|ask`, the tile classes) and the words after „Strona N". */
	function pageRow( page, running ) {
		if ( !page ) {
			return running ? { dot: 'wait', detail: 'sprawdzamy…' } : { dot: 'ask', detail: 'kliknij, żeby sprawdzić' };
		}
		if ( page.error ) return { dot: 'ask', detail: page.error };
		if ( !page.recognised ) {
			return { dot: 'ask', detail: ( page.candidates || [] ).length ? 'wybierz szablon' : 'podaj materiał i rozmiar' };
		}
		if ( page.bare_template ) return { dot: 'ask', detail: 'czysty szablon' };
		const levels = ( page.checks || [] ).map( ( check ) => check.level );
		const dot = levels.includes( 'red' ) ? 'red' : levels.includes( 'amber' ) ? 'amber' : 'green';
		return { dot, detail: subjectLine( page ) || 'sprawdzona' };
	}

	/** The row's accessible name: the dot's colour said in words. */
	function spokenLabel( index, row ) {
		const level = SPOKEN_LEVEL[ row.dot ];
		return `Strona ${ index + 1 }: ${ level ? `${ level }, ` : '' }${ row.detail }`;
	}

	/** The file tile's dot for the combined verdict: an incomplete order is never painted green. */
	function combinedDot( level ) {
		return level === 'incomplete' ? 'amber' : level;
	}

	function pendingText( done, total ) {
		return `Sprawdzamy strony… (${ done } z ${ total })`;
	}

	/** The report's rows: per page an info header „Strona N — …", then that page's red and amber findings. */
	function reportRows( pages, total ) {
		const rows = [];
		for ( let index = 0; index < total; index++ ) {
			const page = pages[ index ];
			const row = pageRow( page, false );
			const verdict = row.dot === 'ask' ? `bez oceny: ${ page ? row.detail : 'nie sprawdzona' }` : row.detail;
			rows.push( { level: 'info', title: `Strona ${ index + 1 } — ${ verdict }`, detail: '' } );
			for ( const check of ( page && page.checks ) || [] ) {
				if ( check.level === 'red' || check.level === 'amber' ) {
					rows.push( { level: check.level, title: check.title || check.code, detail: check.detail || '', fix: check.fix || '' } );
				}
			}
		}
		return rows;
	}

	const api = { combinedDot, pageRow, pendingText, reportRows, spokenLabel, subjectLine };
	if ( typeof module !== 'undefined' && module.exports ) {
		module.exports = api;
	} else {
		root.PrepressBatchPages = api;
	}
} )( typeof window !== 'undefined' ? window : globalThis );
