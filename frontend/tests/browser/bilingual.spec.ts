import { test, expect } from './fixtures/test';
import { detectedItems, createdItem } from './fixtures/data';
import { json } from './fixtures/api';
import { selectLocation, uploadPhoto, analyzePhotos } from './helpers/scan';

for (const project of ['desktop', '@mobile']) {
	test(`one bilingual pair survives review, language changes and reload ${project}`, async ({
		page,
		api,
	}) => {
		if (project === '@mobile') await page.setViewportSize({ width: 320, height: 740 });
		let calls = 0;
		const writes: unknown[] = [];
		api.on('POST', '/api/tools/vision/detect', () => {
			calls++;
			return json({
				...detectedItems(['Кроссовки']),
				items: [
					{
						name: 'Кроссовки',
						description: 'Синяя пара',
						quantity: 1,
						custom_fields: { quantity_unit: 'pair', Owner: 'Keep' },
					},
				],
			});
		});
		api.on('POST', '/api/items', (request) => {
			writes.push(request.postDataJSON());
			return json(createdItem('pair'));
		});
		api.on('POST', '/api/items/pair/attachments', () => json({}));
		await selectLocation(page);
		await uploadPhoto(page);
		await analyzePhotos(page);
		await page.getByRole('button', { name: 'Extended Fields' }).click();
		await page.getByLabel('Language of the translation').selectOption('en');
		const name = page.locator('#translation-name');
		const details = page.locator('#translation-description');
		await name.fill('Sneakers');
		await details.fill('Blue pair — EU 42');
		await page.getByRole('button', { name: 'Русский' }).click();
		await expect(page.getByLabel('Название', { exact: true })).toHaveValue('Кроссовки');
		await expect(page.getByLabel('Описание', { exact: true })).toHaveValue('Синяя пара');
		await expect(page.getByLabel('Название на втором языке · EN')).toHaveValue('Sneakers');
		await expect(page.getByRole('status').filter({ hasText: /^Saved$/ })).toBeVisible();
		await page.reload();
		await page.getByRole('button', { name: 'Resume Session' }).click();
		await expect(name).toHaveValue('Sneakers');
		await expect(details).toHaveValue('Blue pair — EU 42');
		await expect(page.getByLabel('Owner', { exact: true })).toHaveValue('Keep');
		await expect(page.locator('[id^="property-domovoy."]')).toHaveCount(0);
		await page.getByRole('button', { name: 'Confirm', exact: true }).click();
		await expect(page).toHaveURL(/\/summary$/);
		const choose = page.getByLabel('Язык карточек');
		await expect(page.getByText('Sneakers', { exact: true })).toBeVisible();
		const heading = page.getByRole('heading', { name: 'Кроссовки', exact: true });
		await expect(heading).toBeVisible();
		expect(await heading.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
		await expect(page.getByText('Кроссовки', { exact: true })).toBeVisible();
		await choose.selectOption('ru');
		await expect(page.getByText('Sneakers', { exact: true })).toHaveCount(0);
		await expect(page.getByText('Синяя пара', { exact: true })).toBeVisible();
		await choose.selectOption('en');
		await expect(page.getByText('Blue pair — EU 42', { exact: true })).toBeVisible();
		await expect(page.getByText('Кроссовки', { exact: true })).toHaveCount(0);
		await expect(page.getByText('×1 pair')).toBeVisible();
		expect(writes).toEqual([]);
		await page.getByRole('button', { name: /Submit All Items/ }).click();
		await expect(page).toHaveURL(/\/success$/);
		expect(calls).toBe(1);
		expect(writes).toEqual([
			expect.objectContaining({
				items: [
					expect.objectContaining({
						name: 'Кроссовки',
						description: 'Синяя пара',
						quantity: 1,
						custom_fields: {
							quantity_unit: 'pair',
							Owner: 'Keep',
							'domovoy.text.v1': 'en',
							'domovoy.name.en': 'Sneakers',
							'domovoy.description.en': 'Blue pair — EU 42',
						},
					}),
				],
			}),
		]);
	});
}
test('missing name falls back to original and markup stays plain text', async ({ page, api }) => {
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Mug'])));
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	await page.getByRole('button', { name: 'Extended Fields' }).click();
	await page.getByLabel('Language of the translation').selectOption('ru');
	await page.locator('#translation-name').fill('Кружка');
	await page.locator('#translation-name').clear();
	const text = '<b>На кухне</b> ☕';
	await page.locator('#translation-description').fill(text);
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await page.getByLabel('Show item text in').selectOption('ru');
	await expect(page.getByText('Mug', { exact: true })).toBeVisible();
	await expect(page.getByText(text, { exact: true })).toBeVisible();
});
test('leave an existing custom field untouched', async ({ page, api }) => {
	api.on('POST', '/api/tools/vision/detect', () =>
		json({
			...detectedItems(['Lamp']),
			items: [{ name: 'Lamp', quantity: 1, custom_fields: { 'Domovoy.Name.RU': 'User text' } }],
		})
	);
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	await page.getByRole('button', { name: 'Extended Fields' }).click();
	await expect(page.getByText(/An existing field uses/)).toBeVisible();
	await expect(page.getByLabel('Domovoy.Name.RU')).toHaveValue('User text');
	await expect(page.locator('#translation-language')).toHaveCount(0);
});
