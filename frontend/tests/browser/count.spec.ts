import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { createdItem, detectedItems } from './fixtures/data';
import { analyzePhotos, selectLocation, uploadPhoto } from './helpers/scan';

test('bottles retain quantity, volume and unrelated fields through edits and submission @mobile', async ({
	page,
	api,
}) => {
	let created: unknown;
	api.on('POST', '/api/tools/vision/detect', () =>
		json({
			...detectedItems(['Water']),
			items: [
				{ name: 'Water', quantity: 2, custom_fields: { quantity_unit: 'pcs', Source: 'Keep' } },
			],
		})
	);
	api.on('POST', '/api/items', (req) => {
		created = req.postDataJSON();
		return json(createdItem('water'));
	});
	api.on('PUT', '/api/items/water', () => json({}));
	api.on('POST', '/api/items/water/attachments', () => json({}));
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	const unit = page.getByLabel('Count unit', { exact: true });
	await expect(unit).toHaveValue('pcs');
	await unit.selectOption('bottle');
	await page.getByText('Contents per unit (optional)').click();
	await page.getByLabel('Volume (ml)', { exact: true }).fill('1000');
	await expect(page.getByText('Total contents 2 L')).toBeVisible();
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page.getByText('×2 bottles')).toBeVisible();
	await page.getByRole('button', { name: 'Edit item', exact: true }).click();
	await expect(unit).toHaveValue('bottle');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	await expect(page).toHaveURL(/\/success$/);
	expect(created).toMatchObject({
		items: [
			{
				quantity: 2,
				custom_fields: { quantity_unit: 'bottle', volume_per_unit_ml: '1000', Source: 'Keep' },
			},
		],
	});
});
test('unknown size and fractional contents do not invent a count', async ({ page, api }) => {
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Socket set'])));
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	await page.getByLabel('Count unit').selectOption('package');
	await expect(page.getByText(/Total contents/)).toHaveCount(0);
	await page.getByLabel('Count unit').selectOption('set');
	await page.getByText('Contents per unit (optional)').click();
	await page.getByLabel('Pieces', { exact: true }).fill('1.5');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page).toHaveURL(/\/review$/);
	await page.getByLabel('Pieces', { exact: true }).fill('24');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page.getByText('×1 set')).toBeVisible();
	await expect(page.getByText('Total contents 24 pcs')).toBeVisible();
});
