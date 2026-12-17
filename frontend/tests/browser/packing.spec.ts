import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import { uploadPhoto, analyzePhotos, confirmItems, submitItems } from './helpers/scan';

test('box stays with the photo and shows a blocked finish @mobile', async ({ page, api }) => {
	api.recoverable = true;
	let active = 'box-2';
	const snapshot = () => ({
		revision: 2,
		session_id: active + '-session',
		box_id: active,
		box_name: active === 'box-2' ? 'Box 2' : 'Box 3',
		location: { id: 'loc-1', name: 'Storage' },
		closed: false,
		blockers: [],
	});
	api.on('GET', '/api/packing', () => json(snapshot()));
	api.on('POST', '/api/packing', () =>
		json(
			{
				detail: {
					reason: 'Finish the listed drafts',
					blockers: [{ draft_id: 'abcdefgh', index: 0, status: 'incomplete' }],
				},
			},
			409
		)
	);
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Socket'])));
	let parent: string | null = null;
	api.on('POST', /\/drafts\/[^/]+\/save$/, (req) => {
		const data = req.postDataJSON();
		parent = data.items[0].parent_id;
		return json({ ...data, complete: true, rows: [{ status: 'saved', entity_id: 'item-2' }] });
	});
	await page.goto('/location');
	await page.getByRole('button', { name: 'Use current box' }).click();
	await page.getByRole('button', { name: 'Continue to Capture' }).click();
	const panel = page.getByRole('region', { name: 'Packing box' });
	await expect(panel).toContainText('Storage / Box 2');
	await uploadPhoto(page);
	await analyzePhotos(page);
	await expect(panel).toContainText('Storage / Box 2');
	await confirmItems(page, 1);
	await expect(panel).toContainText('Storage / Box 2');
	await panel.getByRole('button', { name: 'Finish box' }).click();
	await expect(panel).toContainText('Draft abcdefgh · Item 1 · incomplete');
	active = 'box-3';
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(panel).toContainText('Storage / Box 2');
	await expect(panel).toContainText('original box');
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	expect(parent).toBe('box-2');
	await page.getByRole('button', { name: /Scan More in Box 2/ }).click();
	await expect(panel).toContainText('Storage / Box 2');

	await page.locator('#collection-selector:visible').click();
	await page.getByRole('option', { name: /Shared/ }).click();
	await expect(panel).toHaveCount(0);
	await expect(page.getByText('Box 2', { exact: true })).toHaveCount(0);
});
