import { selectLocation, uploadPhoto, analyzePhotos } from './helpers/scan';
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test';
import { readFileSync } from 'node:fs';
import type { InventorySchema } from '../../src/lib/api/inventorySchema';

const seed: InventorySchema = JSON.parse(
	readFileSync('../src/homebox_companion/inventory_schema_seed.json', 'utf8')
);
const json = (body: unknown, status = 200) => ({
	status,
	contentType: 'application/json',
	body: JSON.stringify(body),
});

async function installApi(page: Page) {
	const model = {
		schema: structuredClone(seed),
		revision: 0,

		submitted: [] as Record<string, unknown>[],
		detectedFields: { diameter_mm: '2.5', owner_note: 'Keep me' },
	};
	await page.route('**/api/**', async (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		if (path === '/api/settings/inventory-schema') {
			return route.fulfill(json({ schema: model.schema, revision: model.revision }));
		}
		if (path === '/api/settings/inventory-schema/values') {
			const body = req.postDataJSON();
			if (body.revision !== model.revision)
				return route.fulfill(json({ detail: 'Schema revision changed' }, 409));
			const values = { ...body.values };
			for (const [id, value] of Object.entries(values)) {
				if (
					['integer', 'decimal'].includes(model.schema.fields[id]?.kind) &&
					value !== '' &&
					!Number.isFinite(Number(String(value).replace(',', '.')))
				) {
					return route.fulfill(json({ detail: 'Invalid numeric property' }, 422));
				}
			}
			for (const [id, unit] of Object.entries(body.input_units ?? {})) {
				const target = model.schema.fields[id].unit!;
				values[id] = String(
					(Number(values[id].replace(',', '.')) *
						Number(model.schema.units[unit as string].factor)) /
						Number(model.schema.units[target].factor)
				);
			}
			if (body.category) values.inventory_category = body.category;
			return route.fulfill(json({ revision: model.revision, values }));
		}
		if (path === '/api/tools/vision/detect')
			return route.fulfill(
				json({
					items: [
						{
							name: 'Control item',
							quantity: 1,
							custom_fields: model.detectedFields,
						},
					],
					compressed_images: [],
				})
			);
		if (path === '/api/items' && req.method() === 'POST') {
			model.submitted.push(req.postDataJSON().items[0]);
			return route.fulfill(json({ created: [{ id: 'saved-control' }], errors: [] }));
		}
		if (path.endsWith('/attachments')) return route.fulfill(json({}));
		return route.fallback();
	});
	return model;
}

async function openReview(page: Page) {
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	await expect(page.getByLabel('Item category')).toBeVisible();
}

test('category changes retain properties and unit conversion reaches submission', async ({
	page,
}) => {
	const model = await installApi(page);
	Object.assign(model.detectedFields, { quantity_unit: 'package', reviewed_at: 'unverified' });
	await openReview(page);
	await page.getByLabel('Item category').selectOption('screw');
	await page.getByLabel('Diameter', { exact: true }).fill('0.6');
	await page.getByLabel('Input unit for Diameter').selectOption('cm');
	await page.getByLabel('Item category').selectOption('clothing');
	await expect(page.getByLabel('Diameter', { exact: true })).toHaveValue('0.6');
	await expect(page.getByLabel('Input unit for Diameter')).toHaveValue('cm');
	await page.getByLabel('Item category').selectOption('screw');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page).toHaveURL(/\/summary$/);
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	await expect.poll(() => model.submitted.length).toBe(1);
	expect(model.submitted[0]).toMatchObject({
		schema_revision: 0,
		category_id: 'screw',
		custom_fields: {
			diameter_mm: '6',
			owner_note: 'Keep me',
			inventory_category: 'screw',
			quantity_unit: 'package',
		},
	});
	expect(model.submitted[0].custom_fields).not.toHaveProperty('reviewed_at');
});

test('confirmed properties and schema revision survive session recovery', async ({ page }) => {
	const model = await installApi(page);
	await openReview(page);
	await page.getByLabel('Item category').selectOption('screw');
	await page.getByLabel('Diameter', { exact: true }).fill('6.2');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page).toHaveURL(/\/summary$/);
	await expect
		.poll(() =>
			page.evaluate(
				() =>
					new Promise<string | undefined>((resolve, reject) => {
						const open = indexedDB.open('hbc-scan-recovery', 2);
						open.onerror = () => reject(open.error);
						open.onsuccess = () => {
							const db = open.result;
							const tx = db.transaction('sessions', 'readonly');
							const read = tx.objectStore('sessions').getAll();
							read.onsuccess = () =>
								resolve(read.result[0]?.confirmedItems?.[0]?.custom_fields?.diameter_mm);
							read.onerror = () => reject(read.error);
							tx.oncomplete = () => db.close();
						};
					})
			)
		)
		.toBe('6.2');
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	await expect.poll(() => model.submitted.length).toBe(1);
	expect(model.submitted[0]).toMatchObject({
		schema_revision: 0,
		category_id: 'screw',
		custom_fields: { diameter_mm: '6.2', owner_note: 'Keep me' },
	});
});

test('invalid properties stay in Review and do not create an item', async ({ page }) => {
	const model = await installApi(page);
	model.detectedFields.diameter_mm = 'NaN';
	await openReview(page);
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(
		page.getByRole('region', { name: 'Inventory properties' }).getByRole('alert')
	).toContainText('Invalid numeric property');
	await expect(page).toHaveURL(/\/review$/);
	await expect(page.getByLabel('Diameter', { exact: true })).toHaveValue('NaN');
	expect(model.submitted).toEqual([]);
});

test('multiple choice distinguishes an unknown value from a known empty list', async ({ page }) => {
	const model = await installApi(page);
	await openReview(page);
	await page
		.getByRole('combobox', { name: 'Additional property', exact: true })
		.selectOption('applications');
	await page.getByRole('button', { name: 'Add to this item', exact: true }).click();
	await page.getByLabel('Applications', { exact: true }).selectOption(['wood']);
	await page.getByLabel('Applications', { exact: true }).selectOption([]);
	await expect(page.getByText('No choices selected', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Mark Applications as unknown' }).click();
	await expect(page.getByText('Unknown', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	await expect.poll(() => model.submitted.length).toBe(1);
	expect((model.submitted[0].custom_fields as Record<string, string>).applications).toBe('');
});

test('unconfirmed units and values survive a reload before conversion', async ({ page }) => {
	const model = await installApi(page);
	await openReview(page);
	await page.getByLabel('Item category').selectOption('screw');
	await page.getByLabel('Diameter', { exact: true }).fill('0.6');
	await page.getByLabel('Input unit for Diameter').selectOption('cm');
	await expect(
		page.getByRole('status', { name: '', exact: true }).filter({ hasText: /^Saved$/ })
	).toBeVisible();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByLabel('Item category')).toHaveValue('screw');
	await expect(page.getByLabel('Diameter', { exact: true })).toHaveValue('0.6');
	await expect(page.getByLabel('Input unit for Diameter')).toHaveValue('cm');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await page.getByRole('button', { name: 'Edit item', exact: true }).click();
	await expect(page.getByLabel('Diameter', { exact: true })).toHaveValue('6');
	await expect(page.getByLabel('Input unit for Diameter')).toHaveValue('mm');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	await expect.poll(() => model.submitted.length).toBe(1);
	expect(model.submitted[0]).toMatchObject({
		custom_fields: expect.objectContaining({ diameter_mm: '6' }),
	});
});

test('@mobile correct a decimal error and submit the item in the selected unit', async ({
	page,
}) => {
	const model = await installApi(page);
	await openReview(page);
	await page.getByLabel('Item category').selectOption('screw');
	const diameter = page.getByLabel('Diameter', { exact: true });
	await diameter.fill('invalid');
	await page.getByLabel('Input unit for Diameter').selectOption('cm');
	const confirm = page.getByRole('button', { name: 'Confirm', exact: true });
	await confirm.tap();
	await expect(
		page.getByRole('region', { name: 'Inventory properties' }).getByRole('alert')
	).toContainText('Invalid numeric property');
	await expect(diameter).toHaveValue('invalid');
	expect(model.submitted).toEqual([]);
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true
	);
	await diameter.fill('0,6');
	await confirm.tap();
	await page.getByRole('button', { name: /Submit All Items/ }).tap();
	await expect.poll(() => model.submitted.length).toBe(1);
	expect(model.submitted[0]).toMatchObject({
		category_id: 'screw',
		custom_fields: expect.objectContaining({ diameter_mm: '6' }),
	});
});
