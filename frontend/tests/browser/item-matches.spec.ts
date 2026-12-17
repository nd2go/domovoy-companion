import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import { selectLocation, uploadPhoto, analyzePhotos } from './helpers/scan';

for (const outcome of ['Another instance', 'Different item', 'Existing item', 'Change quantity']) {
	test('compare a matching serial and choose ' + outcome, async ({ page, api }) => {
		api.recoverable = true;
		const id = 'aa6837c1-3a4b-4ee3-8780-1c87856f6e2d';
		const writes: unknown[] = [];
		api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Fan'])));
		api.on('POST', '/api/inventory/possible_matches', (req) => {
			expect(req.postDataJSON()).toMatchObject({ name: 'Fan', serial_number: 'F-1' });
			return json({
				items: [
					{
						id,
						name: 'Fan',
						quantity: 2,
						unit: 'pcs',
						path: ['Office', 'Bin 1'],
						matches: ['serial_number'],
						conflicts: [],
						allow_quantity: true,
					},
				],
				more: false,
			});
		});
		api.on('GET', '/api/inventory/stock/' + id, () =>
			json({
				name: 'Fan',
				quantity: 2,
				parent: 'Bin 1',
				revision: 4,
				fingerprint: 'a'.repeat(64),
				history: [],
			})
		);
		api.on('POST', '/api/inventory/stock/' + id, (req) => {
			writes.push(req.postDataJSON());
			return json({ status: 'confirmed' });
		});
		await selectLocation(page);
		await uploadPhoto(page);
		await analyzePhotos(page);
		const button = (name: string) => page.getByRole('button', { name, exact: true });
		await button('Extended Fields').click();
		await page.locator('#review-serial').fill('F-1');
		await button('Check for matches').click();
		await expect(page.getByText('Office / Bin 1')).toBeVisible();
		await expect(page.getByText(/Matches · Serial number/)).toBeVisible();
		await button('Decide later').click();
		await expect(page).toHaveURL(/\/review$/);
		await expect(page.locator('#review-serial')).toHaveValue('F-1');
		await button('Check for matches').click();
		await button(outcome).click();
		expect(writes).toEqual([]);
		const action = outcome === 'Change quantity' ? 'new quantity' : outcome.toLowerCase();
		await button('Confirm ' + action).click();
		if (outcome === 'Another instance' || outcome === 'Different item')
			await expect(page).toHaveURL(/\/summary$/);
		else await expect(page).toHaveURL(/\/capture$/);
		if (outcome === 'Change quantity') {
			expect(writes).toEqual([
				expect.objectContaining({
					amount: 3,
					action: 'recount',
					operation_id: expect.any(String),
					revision: 4,
				}),
			]);
		} else expect(writes).toEqual([]);
		expect(api.requests.some((r) => r.method() === 'POST' && r.url().endsWith('/save'))).toBe(
			false
		);
	});
}
