import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';

test('search combines power and both connector filters and clears a stale count @mobile', async ({
	page,
	api,
}) => {
	api.on('GET', '/api/settings/inventory-schema', () =>
		json({
			revision: 1,
			schema: {
				version: 1,
				fields: {
					power_w: { label: 'Power', kind: 'decimal', unit: 'w' },
					connector_a: { label: 'Connector A', kind: 'text' },
					connector_b: { label: 'Connector B', kind: 'text' },
				},
				units: { w: { label: 'W', dimension: 'power', factor: '1' } },
				categories: {},
				blocks: {},
			},
		})
	);
	api.on('GET', '/api/inventory/list_locations', () => json({ rows: [], complete: true }));
	let calls = 0;
	const queries: URLSearchParams[] = [];
	api.on('GET', '/api/inventory/search_items', (req) => {
		const p = new URL(req.url()).searchParams;
		queries.push(p);
		calls++;
		if (calls === 3) return json({ detail: 'offline' }, 503);
		return json({
			items: [
				{
					id: 'one',
					name: 'USB-C <img>',
					unit: 'pcs',
					reviewed: true,
					quantity: 3,
					fields: {},
					source_note: 'Label',
					path: [{ name: 'Office', progress: 'not_started' }, { name: 'USB-C' }],
					link: '/item/one',
				},
			],
			by_unit: calls === 1 ? { pcs: 3 } : null,
			complete: calls === 1,
			matched_records: calls === 1 ? 1 : null,
			has_more: calls === 1,
		});
	});
	await page.goto('/location');
	await page.getByText('Search inventory', { exact: true }).click();
	await page.getByText('Properties, tags and review').click();
	for (const [i, key] of ['power_w', 'connector_a', 'connector_b'].entries()) {
		await page.getByRole('button', { name: 'Add filter' }).click();
		await page.getByLabel('Property ' + (i + 1)).selectOption(key);
		if (!i) {
			await page.getByLabel('Condition').selectOption('range');
			await page.getByLabel('Minimum').fill('65');
		} else await page.getByLabel('Value', { exact: true }).last().fill('USB-C');
	}
	const find = page.getByRole('button', { name: 'Find items' });
	await find.click();
	await expect(page.getByText(/Records · 1/)).toContainText('3 pcs');
	expect(JSON.parse(queries[0].get('filters')!)).toEqual([{ key: 'power_w', minimum: '65' }]);
	expect(queries[0].getAll('field')).toEqual(['connector_a=USB-C', 'connector_b=USB-C']);
	await expect(page.locator('article[data-item-id]')).toContainText('USB-C <img>');
	await expect(page.locator('article[data-item-id] img')).toHaveCount(0);
	await page.getByRole('button', { name: 'Next', exact: true }).click();
	await expect(page.getByText(/Incomplete results/)).toBeVisible();
	await expect(page.getByText(/Records · 1/)).toHaveCount(0);
	expect(queries[1].get('offset')).toBe('20');
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true
	);
	await find.click();
	await expect(page.getByText(/Check the filters/)).toBeVisible();
	await expect(page.locator('article[data-item-id]')).toHaveCount(0);
});

test('a partial group move stops before the next item and hides stale totals @mobile', async ({
	page,
	api,
}) => {
	const rows = ['Bolt', 'Nut', 'Washer'].map((name) => ({
		name,
		id: name,
		quantity: 1,
		unit: 'pcs',
		fields: {},
		reviewed: true,
		photo_ids: [],
		path: [
			{ id: 'desk', name: 'Desk' },
			{ id: name, name },
		],
		link: '/item/' + name,
	}));
	api.on('GET', '/api/inventory/list_locations', () =>
		json({ rows: [{ id: 'shelf', name: 'Shelf', depth: 0 }], complete: true })
	);
	api.on('GET', '/api/inventory/search_items', () =>
		json({
			items: rows,
			matched_records: 3,
			by_unit: { pcs: 3 },
			available_by_unit: { pcs: 3 },
			complete: true,
			has_more: false,
		})
	);
	const sent: string[] = [];
	for (const row of rows) {
		const path = '/api/inventory/stock/' + row.id;
		api.on('GET', path, () =>
			json({ ...row, parent_id: 'desk', revision: 0, fingerprint: 'a'.repeat(64) })
		);
		api.on('POST', path, (request) => {
			expect(request.postDataJSON()).toMatchObject({ action: 'move', parent_id: 'shelf' });
			sent.push(row.name);
			return sent.length === 2 ? json({ detail: 'Timeout' }, 504) : json({ status: 'confirmed' });
		});
	}
	await page.goto('/location');
	await page.getByText('Search inventory', { exact: true }).click();
	await page.getByRole('button', { name: 'Find items' }).click();
	const available = page.getByText(/Confirmed available/);
	await expect(available).toContainText('3 pcs');
	await page.getByText('Move selected items', { exact: true }).click();
	for (const row of rows) await page.getByRole('checkbox', { name: new RegExp(row.name) }).check();
	await page.getByRole('combobox', { name: /Move selection to/ }).selectOption('shelf');
	const move = page.getByRole('button', { name: /Confirm move/ });
	await move.click();
	await expect(page.getByText(/Confirmed moves/)).toContainText('1 / 3');
	await expect(move).toBeDisabled();
	await expect(available).toHaveCount(0);
	await page.getByRole('button', { name: 'Refresh items' }).click();
	await expect(available).toContainText('3 pcs');
	expect(sent).toEqual(['Bolt', 'Nut']);
});
