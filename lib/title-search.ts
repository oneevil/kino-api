export interface TitleSearchQuery {
  text: string;
  values: unknown[];
}

export interface TitleSearchOptions {
  columns: string;
  term: string;
  rawYear: string | null;
  type: "movie" | "tv" | null;
  exact?: boolean;
  thePrefix?: boolean;
  limit: number;
  offset?: number;
}

export function escapeLike(value: string) {
  return value.replace(/[\\%_]/g, "\\$&");
}

function tokenizeTerm(term: string): string[] {
  return term.match(/[\p{L}\p{N}]+/gu) ?? [];
}

/**
 * Normalize the Russian letter `ё` to `е`. Applied to both the query and the
 * database values so «Ёлки 12» and «Елки 12» find the same titles.
 */
function normalizeYo(value: string) {
  return value.replace(/ё/g, "е").replace(/Ё/g, "Е");
}

function normalizedTitle(column: string) {
  return `trim(regexp_replace(replace(lower(${column}), 'ё', 'е'), '[^[:alnum:]]+', ' ', 'g'))`;
}

function titlePrefixClause(column: string, parameter: string) {
  return `replace(lower(${column}), 'ё', 'е') LIKE lower(${parameter}) ESCAPE '\\'`;
}

function aliasPrefixClause(parameter: string) {
  return `replace(lower(a.alias), 'ё', 'е') LIKE lower(${parameter}) ESCAPE '\\'`;
}

function aliasExactClause(parameter: string) {
  return `EXISTS (SELECT 1 FROM item_title_aliases a
    WHERE a.tmdb_id=i.id AND a.media_type=i.media_type
      AND ${normalizedTitle("a.alias")} = ${parameter})`;
}

export function buildTitleSearchQuery(options: TitleSearchOptions): TitleSearchQuery | null {
  const { columns, term, rawYear, type, exact = false, thePrefix = false, limit, offset = 0 } = options;
  const parsedYear = rawYear === null || rawYear.trim() === "" ? null : Number(rawYear);
  if (rawYear !== null && (!Number.isInteger(parsedYear) || parsedYear! < 1870 || parsedYear! > 2200)) return null;

  const tokens = tokenizeTerm(term);
  const effectiveTokens = tokens.length > 0 ? tokens : [term.trim()];
  const normalizedTerm = effectiveTokens.map((t) => normalizeYo(t).toLowerCase()).join(" ");

  const values: unknown[] = [normalizedTerm];
  const normalizedParam = "$1";

  const theExactClause = thePrefix && /^[a-zA-Z0-9]/.test(term) && effectiveTokens[0]?.toLowerCase() !== "the"
    ? ` OR ${normalizedTitle("i.original_title")} = ('the ' || ${normalizedParam})`
    : "";

  const firstToken = normalizeYo(effectiveTokens[0]?.toLowerCase() ?? term.toLowerCase());
  const basePattern = `${effectiveTokens.map((t) => escapeLike(normalizeYo(t))).join("%")}%`;

  let titleClauses: string[];
  let aliasClauses: string[];

  if (exact) {
    const firstTokenParameter = `$${values.push(`${escapeLike(firstToken)}%`)}`;
    const prefixClauses: string[] = [
      titlePrefixClause("i.title_ru", firstTokenParameter),
      titlePrefixClause("i.title_en", firstTokenParameter),
      titlePrefixClause("i.original_title", firstTokenParameter),
    ];

    if (thePrefix && /^[a-zA-Z0-9]/.test(term) && effectiveTokens[0]?.toLowerCase() !== "the") {
      const thePrefixParam = `$${values.push(`the ${escapeLike(firstToken)}%`)}`;
      prefixClauses.push(titlePrefixClause("i.original_title", thePrefixParam));
    }

    const exactCondition = `(${normalizedTitle("i.title_ru")} = ${normalizedParam}
      OR ${normalizedTitle("i.title_en")} = ${normalizedParam}
      OR ${normalizedTitle("i.original_title")} = ${normalizedParam}${theExactClause}
      OR ${aliasExactClause(normalizedParam)})`;

    titleClauses = [`(${prefixClauses.join(" OR ")}) AND (${exactCondition})`];
    aliasClauses = [`${aliasPrefixClause(firstTokenParameter)} AND (${exactCondition})`];
  } else {
    const patternParameter = `$${values.push(basePattern)}`;
    titleClauses = [
      titlePrefixClause("i.title_ru", patternParameter),
      titlePrefixClause("i.title_en", patternParameter),
      titlePrefixClause("i.original_title", patternParameter),
    ];

    // Support English titles starting with "The "
    if (thePrefix && /^[a-zA-Z0-9]/.test(term) && effectiveTokens[0]?.toLowerCase() !== "the") {
      const thePattern = `the ${effectiveTokens.map((t) => escapeLike(normalizeYo(t))).join("%")}%`;
      const theParam = `$${values.push(thePattern)}`;
      titleClauses.push(titlePrefixClause("i.original_title", theParam));
    }

    aliasClauses = [aliasPrefixClause(patternParameter)];
  }

  const yearClause = parsedYear === null ? "" : ` AND i.year=$${values.push(parsedYear)}`;
  const typeClause = type === null ? "" : ` AND i.media_type=$${values.push(type)}`;
  const limitParameter = `$${values.push(limit + 1)}`;
  const offsetParameter = `$${values.push(offset)}`;

  return {
    text: `WITH exact_aliases AS MATERIALIZED (
       SELECT DISTINCT a.tmdb_id, a.media_type
       FROM item_title_aliases a
       WHERE replace(lower(a.alias), 'ё', 'е') LIKE lower($2) ESCAPE '\\'
         AND ${normalizedTitle("a.alias")} = ${normalizedParam}
     ),
     candidates AS (
       SELECT i.id, i.media_type
       FROM titles i
       WHERE i.tmdb_status IN ('done', 'ignored')
         AND (i.id > 0 OR i.kp_id IS NOT NULL)
         AND (${titleClauses.join(" OR ")})${yearClause}${typeClause}
       UNION
       SELECT i.id, i.media_type
       FROM item_title_aliases a
       JOIN titles i ON i.id=a.tmdb_id AND i.media_type=a.media_type
       WHERE i.tmdb_status IN ('done', 'ignored')
         AND (i.id > 0 OR i.kp_id IS NOT NULL)
         AND (${aliasClauses.join(" OR ")})${yearClause}${typeClause}
     )
     SELECT ${columns} FROM titles i
     JOIN candidates c ON c.id=i.id AND c.media_type=i.media_type
     LEFT JOIN exact_aliases ea ON ea.tmdb_id=i.id AND ea.media_type=i.media_type
     ORDER BY CASE WHEN ${normalizedTitle("i.title_ru")} = ${normalizedParam}
                     OR ${normalizedTitle("i.title_en")} = ${normalizedParam}
                     OR ${normalizedTitle("i.original_title")} = ${normalizedParam}${theExactClause}
                     OR ea.tmdb_id IS NOT NULL THEN 0 ELSE 1 END,
       (COALESCE(i.popularity, 0) + LOG(GREATEST(COALESCE(i.votes_kp, 0) + COALESCE(i.votes_imdb, 0) + COALESCE(i.votes_tmdb, 0), 1)) * 5) DESC NULLS LAST, i.id ASC
     LIMIT ${limitParameter} OFFSET ${offsetParameter}`,
    values,
  };
}
