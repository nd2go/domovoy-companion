import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';

test.describe('interface preference', () => {
	test.use({ locale: 'ru-RU' });

	for (const screen of ['desktop', '@mobile']) {
		test(`switch languages during sign-in and keep credentials local ${screen}`, async ({
			page,
			api,
		}) => {
			api.setAuthMode('legacy');
			await page.goto('/');
			const html = page.locator('html');
			const russian = page.getByRole('button', { name: 'Русский' });
			const english = page.getByRole('button', { name: 'English' });
			await expect(html).toHaveAttribute('lang', 'ru');
			await expect(russian).toHaveAttribute('aria-pressed', 'true');
			await page.getByLabel('Электронная почта').fill('qa@example.com');
			await page.getByLabel('Пароль', { exact: true }).fill('not-a-real-password');
			await english.press('Enter');
			await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible();
			await expect(html).toHaveAttribute('lang', 'en');
			await expect(page.getByLabel('Email')).toHaveValue('qa@example.com');
			await expect(page.getByLabel('Password', { exact: true })).toHaveValue('not-a-real-password');
			await expect(page).toHaveURL('/');
			await page.reload();
			await expect(english).toHaveAttribute('aria-pressed', 'true');
			await russian.press('Space');
			await page.reload();
			await expect(page.getByRole('heading', { name: 'С возвращением' })).toBeVisible();
			await expect(page.getByRole('button', { name: 'Показать пароль' })).toBeVisible();
			expect(api.requests.filter((r) => r.method() !== 'GET')).toEqual([]);
			api.on('POST', '/api/login', () =>
				json({ detail: 'Invalid email or password.', code: 'AUTH_FAILED' }, 401)
			);
			await page.getByLabel('Электронная почта').fill('qa@example.com');
			await page.getByLabel('Пароль', { exact: true }).fill('wrong');
			await page.getByRole('button', { name: 'Войти' }).click();
			await expect(page.getByText('Неверная почта или пароль.', { exact: true })).toBeVisible();
		});
		test(`navigation follows the interface and leaves model output alone ${screen}`, async ({
			page,
			api,
		}) => {
			await page.goto('/settings');
			const itemRole = screen === '@mobile' ? 'menuitem' : 'link';
			const nav = page.getByRole('navigation', { name: 'Основная навигация' });
			await expect(nav.getByRole(itemRole, { name: 'Настройки' })).toHaveAttribute(
				'aria-current',
				'page'
			);
			await expect(nav.getByRole(itemRole, { name: 'Съёмка' })).toBeVisible();
			await page.getByRole('button', { name: 'General Settings' }).click();
			const output = page.locator('#output_language');
			await output.fill('Portuguese');
			const before = api.requests.length;
			await page.getByRole('button', { name: 'English' }).click();
			await expect(
				page
					.getByRole('navigation', { name: 'Main navigation' })
					.getByRole(itemRole, { name: 'Scan' })
			).toBeVisible();
			await expect(page).toHaveURL('/settings');
			await expect(output).toHaveValue('Portuguese');
			await page.getByRole('button', { name: 'Русский' }).click();
			await expect(nav).toBeVisible();
			await expect(output).toHaveValue('Portuguese');
			expect(api.requests.slice(before).filter((r) => r.method() !== 'GET')).toEqual([]);
			expect(
				await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)
			).toBe(true);
		});
	}
	test('show the connection error with an invalid language preference', async ({ page, api }) => {
		await page.addInitScript(() => localStorage.setItem('hbc-ui-language', '__proto__'));
		api.on('GET', '/api/homebox/connection', () =>
			json({ detail: 'Homebox is unavailable. Please retry.', code: 'HOMEBOX_UNAVAILABLE' }, 503)
		);
		await page.goto('/location');
		await expect(
			page.getByText('Homebox недоступен. Попробуйте снова.', { exact: true })
		).toBeVisible();
		await page.getByRole('button', { name: 'English' }).click();
		await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
		await expect(
			page.getByText('Homebox is unavailable. Please retry.', { exact: true })
		).toBeVisible();
		expect(api.requests.filter((r) => r.url().endsWith('/api/homebox/connection'))).toHaveLength(1);
	});
});
test.describe('browser fallback', () => {
	test.use({ locale: 'pt-PT' });
	test('a blocked preference still allows a temporary switch', async ({ page, api }) => {
		api.setAuthMode('legacy');
		await page.addInitScript(() => {
			const originalGet = Storage.prototype.getItem;
			const originalSet = Storage.prototype.setItem;
			Storage.prototype.getItem = function (key) {
				if (key === 'hbc-ui-language') throw new DOMException('Denied', 'SecurityError');
				return originalGet.call(this, key);
			};
			Storage.prototype.setItem = function (key, value) {
				if (key === 'hbc-ui-language') throw new DOMException('Denied', 'QuotaExceededError');
				originalSet.call(this, key, value);
			};
		});
		await page.goto('/');
		await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
		await page.getByRole('button', { name: 'Русский' }).click();
		await expect(page.getByText('После перезагрузки выбор сбросится.')).toBeVisible();
		await expect(page.getByRole('button', { name: 'Войти' })).toBeVisible();
		await page.reload();
		await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
	});
});
