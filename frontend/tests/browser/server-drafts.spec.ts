import { expect, test, type Page } from '@playwright/test';

const json = (body: unknown, status = 200) => ({
	status,
	contentType: 'application/json',
	body: JSON.stringify(body),
});

interface Submission {
	name: string;
}

async function openSummary(
	page: Page,
	itemNames: string[],
	submissions: Submission[],
	options: {
		authMode?: 'legacy' | 'api_key';
		selectedGroupId?: string;
		expireOnItem?: string;
		incompleteItem?: string;
		failedUploadCleanup?: boolean;
		operations?: string[];
		tags?: { id: string; name: string }[];
		detectedItemFields?: Record<string, unknown>;
		beforeConfirm?: (page: Page) => Promise<void>;
		skipSubmit?: boolean;
		compressedImages?: boolean;
		duringDetection?: (page: Page) => Promise<void>;
		failFirstUpload?: boolean;
	} = {}
) {
	if (options.authMode === 'legacy') {
		await page.addInitScript((groupId) => {
			localStorage.setItem('hbc_token', 'valid-token');
			localStorage.setItem('hbc_token_expires', new Date(Date.now() + 3_600_000).toISOString());
			if (groupId) localStorage.setItem('hbc_group_id', groupId);
		}, options.selectedGroupId);
	}
	let expired = false;
	let originalUploadFailed = false;
	const draftRevisions = new Map<string, number>();
	const savedDrafts = new Map<
		string,
		{
			id: string;
			revision: number;
			photos: { id: string; filename: string; mime: string; size: number; checksum: string }[];
			state: Record<string, unknown>;
		}
	>();
	await page.route('**/api/**', async (route) => {
		const request = route.request();
		const path = new URL(request.url()).pathname;
		if (path === '/api/drafts' && request.method() === 'GET')
			return route.fulfill(json([...savedDrafts.values()]));
		if (path === '/api/drafts' && request.method() === 'POST') {
			const id = request.postDataJSON().id as string;
			const revision = draftRevisions.get(id) ?? 0;
			draftRevisions.set(id, revision);
			const draft = savedDrafts.get(id) ?? { id, revision, photos: [], state: {} };
			savedDrafts.set(id, draft);
			return route.fulfill(json(draft, 201));
		}
		if (/^\/api\/drafts\/[^/]+\/derived\/[0-9a-f]{64}$/.test(path)) {
			if (request.method() === 'PUT')
				return route.fulfill(json({ checksum: path.split('/').at(-1) }));
			return route.fulfill({
				status: 200,
				contentType: 'image/png',
				body: Buffer.from(
					'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
					'base64'
				),
			});
		}
		if (/^\/api\/drafts\/[^/]+\/photos\/[^/]+\/original$/.test(path))
			return route.fulfill({
				status: 200,
				contentType: 'application/octet-stream',
				body: Buffer.from(
					'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
					'base64'
				),
			});
		const draftMatch = path.match(/^\/api\/drafts\/([^/]+)(?:\/photos\/([^/]+))?$/);
		if (draftMatch && request.method() === 'PUT') {
			if (options.failFirstUpload && !originalUploadFailed) {
				originalUploadFailed = true;
				return route.fulfill(
					json({ detail: 'Not enough space to retain the original photo' }, 507)
				);
			}
			const photo = {
				id: draftMatch[2],
				filename: 'item.png',
				mime: 'image/png',
				checksum: 'synthetic',
				size: 67,
			};
			savedDrafts.get(draftMatch[1])?.photos.push(photo);
			return route.fulfill(json(photo));
		}
		if (draftMatch && request.method() === 'PATCH') {
			const revision = (draftRevisions.get(draftMatch[1]) ?? 0) + 1;
			draftRevisions.set(draftMatch[1], revision);
			const draft = savedDrafts.get(draftMatch[1])!;
			draft.revision = revision;
			draft.state = request.postDataJSON().state;
			return route.fulfill(json(draft));
		}
		if (path === '/api/llm/readiness')
			return route.fulfill(
				json({
					backend: 'litellm',
					ready: true,
					model: 'test',
					reason: null,
					profile_revision: 'test',
					timeout_seconds: 120,
					max_parallelism: 30,
					chat_available: true,
				})
			);
		options.operations?.push(`${request.method()} ${path}`);
		if (path === '/api/config') {
			return route.fulfill(
				json({
					auth_mode: options.authMode ?? 'api_key',
					is_demo_mode: false,
					demo_mode_explicit: false,
					homebox_url: 'http://homebox.test',
					ai_request_timeout_seconds: 180,
					llm_model: 'gpt-5-mini',
					update_check_enabled: false,
					image_quality: 'high',
					log_level: 'INFO',
					capture_max_images: 10,
					capture_max_file_size_mb: 20,
					print_enabled: false,
				})
			);
		}
		if (path === '/api/homebox/connection') {
			return route.fulfill(
				json({
					connected: true,
					context_id: 'deployment:user',
					user_id: 'user-1',
					default_group_id: 'g1',
				})
			);
		}
		if (path === '/api/groups') {
			return route.fulfill(
				json([
					{ id: 'g1', name: 'Personal' },
					...(options.selectedGroupId ? [{ id: options.selectedGroupId, name: 'Shared' }] : []),
				])
			);
		}
		if (path === '/api/login') {
			return route.fulfill(
				json({ token: 'new-token', expires_at: new Date(Date.now() + 3_600_000).toISOString() })
			);
		}
		if (path === '/api/refresh') return route.fulfill(json({ detail: 'Session expired' }, 401));
		if (path === '/api/locations/tree') {
			return route.fulfill(json([{ id: 'loc-1', name: 'Storage', itemCount: 0, children: [] }]));
		}
		if (path === '/api/locations/loc-1') {
			return route.fulfill(json({ id: 'loc-1', name: 'Storage', itemCount: 0, children: [] }));
		}
		if (path === '/api/tags') return route.fulfill(json(options.tags ?? []));
		if (path === '/api/version') {
			return route.fulfill(
				json({ version: 'test', latest_version: null, update_available: false })
			);
		}
		if (path === '/api/field-preferences') return route.fulfill(json({ default_tag_id: null }));
		if (path === '/api/tools/vision/detect') {
			await options.duringDetection?.(page);
			return route.fulfill(
				json({
					items: itemNames.map((name) => ({
						name,
						quantity: 1,
						description: `${name} photo`,
						...options.detectedItemFields,
					})),
					compressed_images: options.compressedImages
						? [
								{
									mime_type: 'image/png',
									data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
								},
							]
						: [],
				})
			);
		}
		if (path === '/api/items' && request.method() === 'POST') {
			const name = request.postDataJSON().items[0].name as string;
			submissions.push({ name });
			if (name === options.expireOnItem && !expired) {
				expired = true;
				return route.fulfill(json({ detail: 'Session expired' }, 401));
			}
			if (name.startsWith('Bad')) {
				return route.fulfill(json({ created: [], errors: [`${name} rejected`] }, 207));
			}
			if (name === options.incompleteItem) {
				return route.fulfill(
					json(
						{
							created: [{ id: `created-${submissions.length}` }],
							errors: [`Authentication failed for '${name}'`],
						},
						207
					)
				);
			}
			return route.fulfill(
				json({ created: [{ id: `created-${submissions.length}` }], errors: [] })
			);
		}
		if (/\/api\/items\/[^/]+\/attachments$/.test(path)) {
			return route.fulfill(
				options.failedUploadCleanup ? json({ detail: 'Upload failed' }, 400) : json({})
			);
		}
		if (
			/\/api\/items\/[^/]+$/.test(path) &&
			request.method() === 'DELETE' &&
			options.failedUploadCleanup
		) {
			return route.fulfill(json({ detail: 'Cleanup failed' }, 400));
		}
		return route.fulfill(json({}));
	});

	await page.goto('/location');
	await page.getByRole('button', { name: /Storage/ }).click();
	await page.getByRole('button', { name: 'Select current location' }).click();
	await page.getByRole('button', { name: 'Continue to Capture' }).click();
	await page
		.locator('input[type="file"]')
		.first()
		.setInputFiles({
			name: 'item.png',
			mimeType: 'image/png',
			buffer: Buffer.from(
				'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
				'base64'
			),
		});
	await page.getByRole('button', { name: /Analyze with AI/ }).click();
	if (options.failFirstUpload) {
		await expect(
			page.getByText('Not enough space to retain the original photo', { exact: true })
		).toBeVisible();
		await expect(page.getByAltText('Captured 1')).toBeVisible();
		expect(
			options.operations?.filter((operation) => operation.endsWith('/tools/vision/detect'))
		).toHaveLength(0);
		await page.getByRole('button', { name: /Analyze with AI/ }).click();
	}
	await expect(page).toHaveURL(/\/review$/);
	await options.beforeConfirm?.(page);
	for (let index = 0; index < itemNames.length; index++) {
		await page.getByRole('button', { name: 'Confirm' }).click();
	}
	await expect(page).toHaveURL(/\/summary$/);
	if (!options.skipSubmit) await page.getByRole('button', { name: /Submit All Items/ }).click();
}

for (const rejected of [false, true]) {
	test(`AI correction locks the form and restores it after ${rejected ? 'failure' : 'success'}`, async ({
		page,
	}) => {
		let release!: () => void;
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		await openSummary(page, ['Control lamp'], [], {
			beforeConfirm: async (page) => {
				await page.route('**/api/tools/vision/correct', async (route) => {
					await pending;
					await route.fulfill(
						rejected
							? json({ detail: 'Control failure' }, 500)
							: json({
									items: [{ name: 'Control lamp', quantity: 1, description: 'Corrected' }],
									message: 'Done',
								})
					);
				});
				await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
				await page.getByPlaceholder(/The brand is Sony/).fill('Correct the description.');
				const requested = page.waitForRequest('**/api/tools/vision/correct');
				await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
				await requested;
				try {
					await expect(page.getByLabel('Name', { exact: true })).toBeDisabled();
					await expect(page.getByRole('button', { name: 'Confirm', exact: true })).toBeDisabled();
				} finally {
					release();
				}
				await expect(page.getByLabel('Name', { exact: true })).toBeEnabled();
				await expect(page.getByLabel('Description')).toHaveValue(
					rejected ? 'Control lamp photo' : 'Corrected'
				);
				await page.getByLabel('Name', { exact: true }).fill('Manual lamp');
			},
		});
		await expect(page).toHaveURL(/\/success$/);
	});
}

for (const suggestedTags of [[], ['suggested-tag']]) {
	test(`AI correction keeps selected fields and tags, suggestions=${suggestedTags.length}`, async ({
		page,
	}) => {
		const submitted = page.waitForRequest(
			(request) => request.url().endsWith('/api/items') && request.method() === 'POST'
		);
		await openSummary(page, ['Control drill'], [], {
			tags: [
				{ id: 'manual-tag', name: 'Manual tag' },
				{ id: 'suggested-tag', name: 'Suggested tag' },
			],
			detectedItemFields: {
				manufacturer: 'Control maker',
				model_number: 'M1',
				serial_number: 'S1',
				purchase_price: 0,
				notes: 'Keep this note',
				custom_fields: { Source: 'Label', Color: 'Red' },
			},
			beforeConfirm: async (page) => {
				await page.route('**/api/tools/vision/correct', (route) =>
					route.fulfill(
						json({
							items: [
								{
									name: 'Control drill',
									quantity: 1,
									description: 'Corrected description',
									manufacturer: null,
									serial_number: null,
									tag_ids: suggestedTags,
									custom_fields: { Color: 'Blue' },
								},
							],
							message: 'Control correction',
						})
					)
				);
				await page.getByRole('button', { name: 'Manual tag', exact: true }).click();
				await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
				await page.getByPlaceholder(/The brand is Sony/).fill('Correct the description.');
				await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
				await expect(page.getByLabel('Description')).toHaveValue('Corrected description');
				await expect(page.getByRole('button', { name: 'Manual tag', exact: true })).toHaveAttribute(
					'aria-pressed',
					'true'
				);
			},
		});
		const item = (await submitted).postDataJSON().items[0];
		expect(item.tag_ids).toEqual(['manual-tag', ...suggestedTags]);
		expect(item.manufacturer).toBe('Control maker');
		expect(item.model_number).toBe('M1');
		expect(item.serial_number).toBe('S1');
		expect(item.purchase_price).toBe(0);
		expect(item.notes).toBe('Keep this note');
		expect(item.custom_fields).toEqual({ Source: 'Label', Color: 'Blue' });
		await expect(page).toHaveURL(/\/success$/);
	});
}

test('server draft survives cleared IndexedDB', async ({ page }) => {
	await openSummary(page, ['Bad lamp'], []);
	await page.evaluate(async () => {
		const database = await new Promise<IDBDatabase>((resolve, reject) => {
			const request = indexedDB.open('hbc-scan-recovery');
			request.onsuccess = () => resolve(request.result);
			request.onerror = () => reject(request.error);
		});
		await new Promise<void>((resolve, reject) => {
			const transaction = database.transaction('sessions', 'readwrite');
			transaction.objectStore('sessions').clear();
			transaction.oncomplete = () => resolve();
			transaction.onerror = () => reject(transaction.error);
		});
		database.close();
	});
	await page.reload();
	await expect(page).toHaveURL(/\/location$/);
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page).toHaveURL(/\/summary$/);
	await expect(page.getByText('Bad lamp', { exact: true })).toBeVisible();
});

test('failed original upload keeps the photo and requires an explicit retry before analysis', async ({
	page,
}) => {
	const operations: string[] = [];
	await openSummary(page, ['Control bearing'], [], {
		skipSubmit: true,
		failFirstUpload: true,
		operations,
	});
	expect(operations.filter((operation) => operation.endsWith('/tools/vision/detect'))).toHaveLength(
		1
	);
});

test('a late file selection cannot change an active analysis', async ({ page }) => {
	let saved: any;
	page.on('request', (request) => {
		if (request.method() === 'PATCH' && request.url().includes('/api/drafts/'))
			saved = request.postDataJSON().state;
	});
	await openSummary(page, ['Control bearing'], [], {
		skipSubmit: true,
		duringDetection: async (page) => {
			await page
				.locator('input[type="file"]')
				.first()
				.setInputFiles({
					name: 'late.png',
					mimeType: 'image/png',
					buffer: Buffer.from(
						'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
						'base64'
					),
				});
		},
	});
	await expect.poll(() => saved?.status).toBe('confirming');
	expect(saved.images).toHaveLength(1);
	expect(saved.images[0].filename).toBe('item.png');
});

test('server recovery retains compressed photos and custom fields through confirmation', async ({
	page,
}) => {
	const pageErrors: string[] = [];
	page.on('pageerror', (error) => pageErrors.push(error.message));
	const states: Record<string, any>[] = [];
	page.on('request', (request) => {
		if (request.method() === 'PATCH' && request.url().includes('/api/drafts/'))
			states.push(request.postDataJSON().state);
	});
	await openSummary(page, ['Control bearing'], [], {
		skipSubmit: true,
		compressedImages: true,
		detectedItemFields: { custom_fields: { 'Control Note': 'Reviewed value' } },
	});
	await expect.poll(() => states.at(-1)?.status).toBe('confirming');
	const item = states.at(-1)!.confirmedItems[0];
	expect(item.compressedDataUrl).toMatch(/^draft-derived:[0-9a-f]{64}$/);
	expect(item.originalPhotoId).toBe(states.at(-1)!.images[0].id);
	expect(item.custom_fields).toEqual({ 'Control Note': 'Reviewed value' });
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page).toHaveURL(/\/summary$/);
	const submitted = page.waitForRequest(
		(request) => request.url().endsWith('/api/items') && request.method() === 'POST'
	);
	await page.getByRole('button', { name: /Submit All Items/ }).click();
	expect((await submitted).postDataJSON().items[0].custom_fields).toEqual({
		'Control Note': 'Reviewed value',
	});
	await expect(page).toHaveURL(/\/success$/);
	expect(pageErrors).toEqual([]);
});

test('photos added and removed during review survive server recovery', async ({ page }) => {
	let saved: any;
	page.on('request', (request) => {
		if (request.method() === 'PATCH' && request.url().includes('/api/drafts/'))
			saved = request.postDataJSON().state;
	});
	await openSummary(page, ['Control camera'], [], {
		skipSubmit: true,
		beforeConfirm: async (page) => {
			await page.getByRole('button', { name: 'Attached Photos 1' }).click();
			await page.getByRole('button', { name: 'Remove image' }).click();
			await page
				.locator('input[type="file"]')
				.first()
				.setInputFiles({
					name: 'replacement.png',
					mimeType: 'image/png',
					buffer: Buffer.from(
						'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
						'base64'
					),
				});
		},
	});
	await expect.poll(() => saved?.status).toBe('confirming');
	expect(saved.extraPhotos).toHaveLength(1);
	expect(saved.confirmedItems[0].originalPhotoId).toBe(saved.extraPhotos[0].id);
	expect(saved.confirmedItems[0].originalPhotoId).not.toBe(saved.images[0].id);
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await page.getByRole('button', { name: 'Edit item', exact: true }).click();
	await page.getByRole('button', { name: 'Attached Photos 1' }).click();
	await expect(page.getByAltText('Photo 1', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Remove image' }).click();
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect.poll(() => saved?.confirmedItems[0]?.originalPhotoId).toBeNull();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await page.getByRole('button', { name: 'Edit item', exact: true }).click();
	await expect(page.getByText('Add photos below')).toBeVisible();
});

test('browser draft migrates after server lookup has no draft', async ({ page }) => {
	await openSummary(page, ['Bad lamp'], []);
	await expect(page.getByRole('button', { name: 'Retry Failed Items' })).toBeVisible();
	let migrations = 0;
	page.on('request', (request) => {
		if (new URL(request.url()).pathname === '/api/drafts' && request.method() === 'POST') {
			migrations++;
		}
	});
	await page.route('**/api/drafts', (route) =>
		route.request().method() === 'GET' ? route.fulfill(json([])) : route.fallback()
	);
	await page.reload();
	await expect(page.getByText('Server draft')).toBeVisible();
	expect(migrations).toBeGreaterThan(0);
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page).toHaveURL(/\/summary$/);
});

test('different server and browser drafts stay separate', async ({ page }) => {
	await openSummary(page, ['Bad lamp'], []);
	await expect(page.getByRole('button', { name: 'Retry Failed Items' })).toBeVisible();
	const otherId = '11111111-1111-4111-8111-111111111111';
	await page.route('**/api/drafts', (route) =>
		route.request().method() === 'GET'
			? route.fulfill(
					json([
						{
							id: otherId,
							revision: 1,
							photos: [],
							state: {
								id: otherId,
								status: 'capturing',
								images: [{ id: otherId }],
								locationName: 'Other location',
							},
						},
					])
				)
			: route.fallback()
	);
	await page.reload();
	await expect(page.getByRole('heading', { name: 'Server draft' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Browser draft' })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Resume Session' })).toHaveCount(2);
});

test('completed server draft does not revive an older browser copy', async ({ page }) => {
	await openSummary(page, ['Bad lamp'], []);
	await expect(page.getByRole('button', { name: 'Retry Failed Items' })).toBeVisible();
	const draftId = await page.evaluate(async () => {
		const db = await new Promise<IDBDatabase>((resolve, reject) => {
			const open = indexedDB.open('hbc-scan-recovery');
			open.onsuccess = () => resolve(open.result);
			open.onerror = () => reject(open.error);
		});
		const id = await new Promise<string>((resolve, reject) => {
			const request = db.transaction('sessions').objectStore('sessions').getAll();
			request.onsuccess = () => resolve(request.result[0].id);
			request.onerror = () => reject(request.error);
		});
		db.close();
		return id;
	});
	await page.route('**/api/drafts', (route) =>
		route.request().method() === 'GET'
			? route.fulfill(
					json([
						{
							id: draftId,
							revision: 10,
							photos: [],
							state: { id: draftId, status: 'complete', images: [{ id: draftId }] },
						},
					])
				)
			: route.fallback()
	);
	await page.reload();
	await expect(page.getByRole('heading', { name: 'Select Location' })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Resume Session' })).toHaveCount(0);
});
