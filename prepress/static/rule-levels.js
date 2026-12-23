/*
 * The words and counting behind the admin's "Ostrość" controls, as pure functions so Node tests them
 * (tests/rule_levels.test.js); admin.html draws the rows. The same controls appear twice — the shop-wide list
 * and the block inside a material — and both ask these functions the same questions.
 *
 * A LEVELS map is { ruleId: "off" | "info" | "amber" | "red" }. A rule absent from it, or holding anything else,
 * has no override at that scope: it inherits.
 */
( function ( root ) {
	// '' is "no override". At shop scope it reads "jak ocenia reguła" (the rule's own judgement).
	const LEVEL_WORDS = { '': 'jak ocenia reguła', off: 'wyłączona', info: 'informacja', amber: 'uwaga', red: 'błąd' };

	const isLevel = ( value ) => value !== '' && Object.prototype.hasOwnProperty.call( LEVEL_WORDS, value );

	/** The rule ids this map overrides, in the map's own order. */
	function ownRuleIds( levels ) {
		return Object.keys( levels || {} ).filter( ( id ) => isLevel( levels[ id ] ) );
	}

	/** "(2 własne)" or "(brak własnych)" — the count shown on the material block's summary line. */
	function ownCountLabel( count ) {
		return count ? `(${ count } własne)` : '(brak własnych)';
	}

	/** The first option of a material's select: what it falls back to, in the shop's effective level. */
	function inheritLabel( shopLevel ) {
		return `jak w sklepie: ${ LEVEL_WORDS[ isLevel( shopLevel ) ? shopLevel : '' ] }`;
	}

	/** Rule ids split under their headings: [{ key, ids }] in the order of `groupKeys`. An id whose group is not
	 * listed is dropped, which tests/test_app.py keeps from happening by requiring every rule to have one. */
	function groupRuleIds( ruleIds, groups, groupKeys ) {
		return groupKeys.map( ( key ) => ( { key, ids: ruleIds.filter( ( id ) => groups[ id ] === key ) } ) );
	}

	/** Whether a row differs from what is stored — the "niezapisane" marker. */
	function isUnsaved( working, saved, ruleId ) {
		return ( ( working || {} )[ ruleId ] || '' ) !== ( ( saved || {} )[ ruleId ] || '' );
	}

	/** "Inaczej w: Folia (błąd), Mesh (wyłączona)" for a rule some material overrides, else ''. */
	function otherwiseText( ruleId, materials ) {
		const parts = materials
			.filter( ( material ) => isLevel( ( material.rule_levels || {} )[ ruleId ] ) )
			.map( ( material ) => `${ material.name } (${ LEVEL_WORDS[ material.rule_levels[ ruleId ] ] })` );
		return parts.length ? `Inaczej w: ${ parts.join( ', ' ) }` : '';
	}

	/** The line shown after a material is saved. */
	function savedText( name, count ) {
		return count ? `Zapisano ${ name }: ${ count } własne ustawienia ostrości.` : `Zapisano ${ name }.`;
	}

	/** The tail added to a material's "Opis" cell in the table. */
	function tableNote( count ) {
		return count ? ` · ${ count } własne ostrości` : '';
	}

	const api = { LEVEL_WORDS, groupRuleIds, inheritLabel, isUnsaved, otherwiseText, ownCountLabel, ownRuleIds,
		savedText, tableNote };
	if ( typeof module !== 'undefined' && module.exports ) {
		module.exports = api;
	} else {
		root.PrepressRuleLevels = api;
	}
} )( typeof window !== 'undefined' ? window : globalThis );
