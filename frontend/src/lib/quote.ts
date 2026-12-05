// Outreach quotes must be whole cents (the API rejects sub-cent digits rather
// than rounding). Multiply in integer cents so float noise such as
// 99.99 * 3 = 299.96999999999997 becomes 29997 cents, while a genuinely
// sub-cent rate (e.g. 10.005 or 5000.005) stays unbookable. The rate is whole
// cents only when cents / 100 round-trips to the identical double, so only
// representation noise is tolerated, at any magnitude.
export function quoteCents(rate: number, posts: number): number | null {
  if (!Number.isFinite(rate)) return null
  const cents = Math.round(rate * 100)
  if (!Number.isSafeInteger(cents) || cents / 100 !== rate) return null
  const total = cents * posts
  return Number.isSafeInteger(total) ? total : null
}
