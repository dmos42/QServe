import { describe, expect, it, vi } from 'vitest';
import { protocolsRequest } from '../src/lib/api';
import { appendUnique, pagedPath } from '../src/lib/pagination';

describe('pagination', () => {
  it('builds bounded encoded page paths and omits empty filters', () => {
    const path = pagedPath('/api/assets', { site_id: 'site / 1', search: '', domain: undefined }, 500, 100);
    const url = new URL(path, 'https://qserve.internal');
    expect(url.pathname).toBe('/api/assets');
    expect(url.searchParams.get('site_id')).toBe('site / 1');
    expect(url.searchParams.get('offset')).toBe('500');
    expect(url.searchParams.get('limit')).toBe('100');
    expect(url.searchParams.has('search')).toBe(false);
    expect(url.searchParams.has('domain')).toBe(false);
  });

  it('appends only new identifiers without mutating the current page', () => {
    const current = [{ id: '1', value: 'current' }];
    const result = appendUnique(current, [
      { id: '1', value: 'duplicate' },
      { id: '2', value: 'new' },
      { id: '2', value: 'duplicate' },
      { id: '3', value: 'last' },
    ]);
    expect(result.map((item) => item.id)).toEqual(['1', '2', '3']);
    expect(result[0].value).toBe('current');
    expect(current).toHaveLength(1);
  });

  it('requests protocol pages with authentication and scope', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('[]', {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(protocolsRequest('https://qserve.internal', 'secret', 'site / 1', 500, 100)).resolves.toEqual([]);

    const [input, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const url = new URL(input);
    expect(url.pathname).toBe('/api/protocols');
    expect(url.searchParams.get('site_id')).toBe('site / 1');
    expect(url.searchParams.get('offset')).toBe('500');
    expect(url.searchParams.get('limit')).toBe('100');
    expect(init.headers).toMatchObject({ Authorization: 'Bearer secret' });
  });
});
