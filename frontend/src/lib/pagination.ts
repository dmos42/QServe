export const PAGE_SIZE = 100;

export function pagedPath(
  path: string,
  params: Record<string, string | undefined>,
  offset: number,
  limit = PAGE_SIZE,
): string {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, value);
  }
  return `${path}?${query.toString()}`;
}

export function appendUnique<T extends { id: string }>(current: T[], page: T[]): T[] {
  const ids = new Set(current.map((item) => item.id));
  const merged = [...current];
  for (const item of page) {
    if (ids.has(item.id)) continue;
    ids.add(item.id);
    merged.push(item);
  }
  return merged;
}
