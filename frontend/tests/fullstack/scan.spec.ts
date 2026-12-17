import { test, expect } from '@playwright/test';
import { analyzePhotos, confirmItems, submitItems, uploadPhoto } from '../browser/helpers/scan';

test('saves a reviewed photo through Companion to Homebox', async ({ page }) => {
	await page.setViewportSize({ width: 390, height: 844 });
	await page.goto('/location');
	await page.getByRole('button', { name: /Smoke storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByRole('button', { name: 'Place Inside an Item' }).click();
	await page.getByRole('button', { name: /Box 2/ }).click();
	await page.getByRole('button', { name: 'Pack in Box 2' }).click();
	const target = page.getByRole('region', { name: 'Packing box' });
	await expect(target).toContainText('Smoke storage / Box 2');
	await page.getByRole('button', { name: 'Continue to Capture' }).click();
	await expect(page).toHaveURL(/\/capture$/);
	await expect(target).toContainText('Smoke storage / Box 2');
	await uploadPhoto(page);
	await analyzePhotos(page);
	await expect(target).toContainText('Smoke storage / Box 2');
	await expect(page.getByRole('button', { name: 'Smoke verified', exact: true })).toHaveAttribute(
		'aria-pressed',
		'true'
	);
	await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
	await page.getByPlaceholder(/The brand is Sony/).fill('Review this lamp without changing tags');
	await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Confirm', exact: true })).toBeEnabled();
	await expect(page.getByRole('button', { name: 'Smoke verified', exact: true })).toHaveAttribute(
		'aria-pressed',
		'true'
	);
	await page.getByLabel('Name', { exact: true }).fill('Smoke desk lamp');
	await page.getByLabel('Quantity', { exact: true }).fill('7');
	await page.getByLabel('Description', { exact: true }).fill('Recovered description — verified');
	await page.getByLabel('Asset ID', { exact: true }).fill('032-001');
	await page.getByRole('button', { name: 'Extended Fields' }).click();
	await page.getByLabel('Manufacturer', { exact: true }).fill('Smoke Manufacturing');
	await page.getByLabel('Model Number', { exact: true }).fill('Smoke Model');
	await page.getByLabel('Serial Number', { exact: true }).fill('Smoke Serial');
	await page.getByLabel('Purchase Price', { exact: true }).fill('12.34');
	await page.getByLabel('Purchased From', { exact: true }).fill('Smoke Shop');
	await page.getByLabel('Notes', { exact: true }).fill('Recovered notes — 日本語');
	await page.getByLabel('Smoke Material', { exact: true }).fill('Steel — verified');
	await expect(page.getByRole('status').filter({ hasText: /^Saved$/ })).toBeVisible();
	const headers = { 'X-Companion-Request': '1' };
	const current = await (await page.request.get('/api/packing', { headers })).json();
	const choose = async (box_id: string, revision: number) => {
		const response = await page.request.post('/api/packing', {
			headers,
			data: { operation_id: crypto.randomUUID(), action: 'select', box_id, revision },
		});
		expect(response.ok()).toBe(true);
		return response.json();
	};
	const other = await choose(process.env.HBC_TEST_OTHER_BOX!, current.revision);
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session', exact: true }).click();
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Smoke desk lamp');
	await expect(page.getByLabel('Quantity', { exact: true })).toHaveValue('7');
	await expect(page.getByLabel('Asset ID', { exact: true })).toHaveValue('032-001');
	await expect(page.getByLabel('Notes', { exact: true })).toHaveValue('Recovered notes — 日本語');
	await expect(target).toContainText('original box');
	await confirmItems(page, 1);
	await expect(target).toContainText('Smoke storage / Box 2');
	await page.getByRole('button', { name: 'Edit item', exact: true }).click();
	await page.getByLabel('Name', { exact: true }).fill('Smoke desk lamp recovered');
	await expect(page.getByRole('status').filter({ hasText: /^Saved$/ })).toBeVisible();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session', exact: true }).click();
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Smoke desk lamp recovered');
	await confirmItems(page, 1);
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	await page.getByRole('button', { name: /Scan More in Box 2/ }).click();
	await expect(target).toContainText('Smoke storage / Box 2');
	await uploadPhoto(page);
	await analyzePhotos(page);
	await page.getByLabel('Name', { exact: true }).fill('Plain socket');
	await choose(current.box_id, other.revision);
	await confirmItems(page, 1);
	await target.getByRole('button', { name: 'Finish box' }).click();
	await expect(target).toContainText('Finish the listed drafts');
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	await target.getByRole('button', { name: 'Finish box' }).click();
	await expect(page).toHaveURL(/\/location$/);
	await expect(target).toContainText('Closed box');
	await expect(page.getByRole('button', { name: 'Use current box' })).toHaveCount(0);

	for (const [box, qty] of [
		[2, 2],
		[3, 5],
	] as const) {
		await page.getByRole('button', { name: /Smoke storage/ }).click();
		await page.getByRole('button', { name: 'Select current location' }).click();
		await page.getByRole('button', { name: 'Place Inside an Item' }).click();
		await page.getByRole('button', { name: new RegExp('^Box ' + box) }).click();
		await page.getByRole('button', { name: box === 2 ? 'Reopen Box 2' : 'Pack in Box 3' }).click();
		await expect(target).toContainText('Smoke storage / Box ' + box);
		await page.getByRole('button', { name: 'Continue to Capture' }).click();
		await uploadPhoto(page);
		await analyzePhotos(page);
		await page.getByLabel('Name', { exact: true }).fill('Red T-shirt ' + box);
		await page.getByLabel('Description', { exact: true }).fill('Short sleeves');
		const suggestions = page.getByRole('group', { name: 'AI suggestions' });
		await suggestions.getByRole('checkbox', { name: /Color/ }).check();
		await suggestions.getByRole('checkbox', { name: /Fabric finish/ }).check();
		await suggestions.getByRole('button', { name: 'Use for this item' }).click();
		await expect(page.getByLabel('Item category')).toHaveValue('clothing');
		await expect(page.getByLabel('Color', { exact: true })).toHaveValue('red');
		await expect(page.getByLabel('Source', { exact: true })).toHaveValue('Visible red fabric');
		await page.getByLabel('Source', { exact: true }).fill('Manual count from photo');
		await expect(page.getByLabel('Count unit', { exact: true })).toHaveValue('pcs');
		const reviewed = page.getByRole('checkbox', { name: 'I checked the entire card' });
		await reviewed.check();
		await page.getByLabel('Quantity', { exact: true }).fill(String(qty));
		await expect(reviewed).not.toBeChecked();
		await reviewed.check();
		await page.getByRole('button', { name: 'Extended Fields' }).click();
		await page.getByLabel('Language of the translation').selectOption('ru');
		await page.locator('#translation-name').fill('Красная футболка ' + box);
		await page.locator('#translation-description').fill('Короткие рукава');
		await expect(reviewed).not.toBeChecked();
		await expect(page.locator('[id^="property-domovoy."]')).toHaveCount(0);
		await reviewed.check();
		await confirmItems(page, 1);
		const confirmation = page.waitForResponse(
			(r) => r.request().method() === 'POST' && r.url().endsWith('/save')
		);
		await submitItems(page);
		const receipt = await confirmation;
		expect(receipt.ok()).toBe(true);
		const repeat = await page.request.post(receipt.url(), {
			headers,
			data: receipt.request().postDataJSON(),
		});
		expect(await repeat.json()).toEqual(await receipt.json());
		await expect(page).toHaveURL(/\/success$/);
		await target.getByRole('button', { name: 'Finish box' }).click();
		await expect(page).toHaveURL(/\/location$/);
	}
	await page.getByRole('button', { name: /Smoke storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByText('Area overview · Smoke storage').click();
	await expect(page.getByText('Box 2 · Closed')).toBeVisible();
	await expect(page.getByText('Box 3 · Closed')).toBeVisible();
	await page.getByRole('button', { name: 'Start area check' }).click();
	await page
		.getByLabel('Overview photo')
		.setInputFiles('../tests/assets/multi_item_single_image.jpg');
	const pending = page.waitForResponse(
		(r) => r.request().method() === 'POST' && r.url().endsWith('/finish')
	);
	await page.getByRole('button', { name: 'Confirm photo and finish area' }).click();
	const saved = await pending;
	expect(saved.ok()).toBe(true);
	const replay = await page.request.post(saved.url(), { headers });
	expect(await replay.json()).toEqual(await saved.json());
	await expect(page.getByText(/Manual check completed/)).toHaveCount(1);
	await page.getByRole('button', { name: 'Continue inventory' }).click();
	await expect(page.getByLabel('Overview photo')).toBeVisible();
	await expect(page.getByText(/Manual check completed/)).toHaveCount(1);
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true
	);

	await page.goto('/location');
	await page.getByText('Search inventory', { exact: true }).click();
	const panel = page
		.locator('details')
		.filter({ has: page.getByText('Search inventory', { exact: true }) })
		.first();
	await panel.getByLabel('Item or description').fill('T-shirt');
	await panel.getByLabel('Category and subcategories').selectOption('clothing');
	await panel.getByText('Properties, tags and review').click();
	await panel.getByRole('button', { name: 'Add filter' }).click();
	await panel.getByLabel('Property 1').selectOption('color');
	await panel.getByLabel('Value', { exact: true }).fill('red');
	await panel.getByText('Properties, tags and review').click();
	const cards = panel.locator('article[data-item-id]');
	const find = panel.getByRole('button', { name: 'Find items' });
	const ids = () =>
		cards.evaluateAll((nodes) => nodes.map((el) => el.getAttribute('data-item-id')).sort());
	const query = { q: 'T-shirt', category: 'clothing', field: 'color=red' };
	const api = await page.request.get('/api/inventory/search', { headers, params: query });
	expect(api.ok()).toBe(true);
	const expected = (await api.json()).items.map((item: { id: string }) => item.id).sort();
	await find.click();
	await expect(cards).toHaveCount(2);
	expect(await ids()).toEqual(expected);
	await expect(panel.getByRole('status')).toContainText('7 pcs');
	await expect(cards.first()).toContainText('Manual count from photo');
	await expect(cards.first().getByRole('link')).toHaveAttribute('href', /\/item\/[a-f0-9-]+$/);
	const mode = panel.getByLabel('Show item text in');
	await mode.selectOption('ru');
	await expect(cards.first()).toContainText('Короткие рукава');
	await expect(cards.first()).not.toContainText('Short sleeves');
	await expect(cards.first()).toContainText('Красная футболка');
	await expect(cards.first()).not.toContainText('Red T-shirt');
	await mode.selectOption('both');
	await expect(cards.first()).toContainText('Короткие рукава');
	await expect(cards.first()).toContainText('Short sleeves');
	await expect(cards.first()).toContainText('Red T-shirt');
	await expect(cards.first()).toContainText('Красная футболка');
	expect(await ids()).toEqual(expected);
	for (const term of ['красных футболок', 'red shirts']) {
		await panel.getByLabel('Item or description').fill(term);
		await find.click();
		await expect(cards).toHaveCount(2);
		expect(await ids()).toEqual(expected);
		await expect(panel.getByRole('status')).toContainText('7 pcs');
	}
	await mode.selectOption('en');
	await expect(cards.first()).not.toContainText('Красная футболка');
	await mode.selectOption('both');

	const select = panel.getByLabel('Room or container');
	await select.selectOption(process.env.HBC_TEST_OTHER_BOX!);
	await find.click();
	await expect(cards).toHaveCount(1);
	await expect(cards.first()).toContainText('Box 3');
	await expect(panel.getByRole('status')).toContainText('5 pcs');
	await panel.getByLabel('Item or description').fill('not-in-this-home');
	await find.click();
	await expect(panel.getByRole('status')).toContainText('Records · 0');
	await expect(panel.getByText(/Unchecked areas/)).toBeVisible();
	await page.getByText('Search inventory', { exact: true }).click();

	await page.getByText('Inventory progress', { exact: true }).click();
	await expect(page.getByText('Smoke storage · Recount required')).toBeVisible();
	const box2 = page.getByRole('listitem').filter({ hasText: 'Box 2 · Complete' }).last();
	await expect(box2).toContainText('3 records');
	await expect(box2).toContainText('2 pcs');
	await expect(page.getByText('Box 3 · Complete')).toBeVisible();
	await page.getByRole('button', { name: 'Return to Smoke storage' }).click();
	await expect(page.getByText('Area overview · Smoke storage')).toBeVisible();
});
