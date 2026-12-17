import { readFileSync } from 'node:fs';
import type { BrowserContext, Request, Route } from '@playwright/test';
import { config, fieldPreferences, groups, location, type AuthMode } from './data';
import { fontCss } from './fonts';

const schema = JSON.parse(
	readFileSync('../src/homebox_companion/inventory_schema_seed.json', 'utf8')
);

export type Reply = { status: number; contentType: string; body: string | Buffer };
export type Handler = (request: Request) => Reply | Promise<Reply>;
type Entry = { method: string; path: string | RegExp; handler: Handler };

export const json = (body: unknown, status = 200): Reply => ({
	status,
	contentType: 'application/json',
	body: JSON.stringify(body),
});

export const sse = (events: Array<{ event: string; data: unknown }>): Reply => ({
	status: 200,
	contentType: 'text/event-stream',
	body: events
		.map(({ event, data }) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
		.join(''),
});

export interface RequestGate {
	promise: Promise<void>;
	release(): void;
}

export class MockApi {
	recoverable = false;
	confirmedDraft = false;
	jobs: Record<string, unknown>[] = [];
	readonly requests: Request[] = [];
	readonly unknown: string[] = [];
	readonly external: string[] = [];
	readonly routeErrors: string[] = [];
	private entries: Entry[] = [];
	private gates: RequestGate[] = [];
	private allowedPageErrors: RegExp[] = [];
	private mode: AuthMode = 'api_key';

	constructor(private context: BrowserContext) {
		this.installBaseline();
	}

	setAuthMode(mode: AuthMode): void {
		this.mode = mode;
	}

	allowPageError(pattern: RegExp): void {
		this.allowedPageErrors.push(pattern);
	}

	isAllowedPageError(message: string): boolean {
		return this.allowedPageErrors.some((pattern) => pattern.test(message));
	}

	on(method: string, path: string | RegExp, handler: Handler): void {
		this.entries.push({ method: method.toUpperCase(), path, handler });
	}

	gate(): RequestGate {
		let release!: () => void;
		const promise = new Promise<void>((resolve) => (release = resolve));
		const gate = { promise, release };
		this.gates.push(gate);
		return gate;
	}

	releaseGates(): void {
		for (const gate of this.gates) gate.release();
		this.gates = [];
	}

	async install(): Promise<void> {
		await this.context.route('**/*', async (route) => this.dispatch(route));
	}

	private async dispatch(route: Route): Promise<void> {
		const request = route.request();
		const url = new URL(request.url());
		const path = url.pathname;
		if (url.origin !== 'http://127.0.0.1:4173') {
			// app.html imports Google Fonts. Local, pinned fonts keep rendering deterministic.
			if (url.hostname === 'fonts.googleapis.com' && path.startsWith('/css')) {
				await route.fulfill({ status: 200, contentType: 'text/css', body: fontCss });
				return;
			}
			this.external.push(`${request.method()} ${request.url()}`);
			await route.abort();
			return;
		}
		if (!path.startsWith('/api/')) {
			await route.continue();
			return;
		}
		this.requests.push(request);
		const entry = [...this.entries]
			.reverse()
			.find(
				({ method, path: match }) =>
					method === request.method() &&
					(typeof match === 'string' ? match === path : match.test(path))
			);
		if (!entry) {
			this.unknown.push(`${request.method()} ${path}${url.search}`);
			await route.abort();
			return;
		}
		try {
			await route.fulfill(await entry.handler(request));
		} catch (error) {
			this.routeErrors.push(`${request.method()} ${path}: ${String(error)}`);
			await route.abort().catch(() => {});
		}
	}

	private installBaseline(): void {
		this.on('GET', '/api/config', () => json(config(this.mode)));
		this.on('GET', '/api/homebox/connection', () =>
			json({
				connected: true,
				context_id: 'deployment:user',
				user_id: 'user-1',
				default_group_id: 'g1',
			})
		);
		this.on('GET', '/api/groups', () => json(groups()));
		this.on('GET', '/api/version', () =>
			json({ version: 'test', latest_version: null, update_available: false })
		);
		this.on('GET', '/api/locations/tree', () => json([location()]));
		this.on('GET', '/api/locations/loc-1', () => json(location()));
		this.on('GET', '/api/locations', () => json([]));
		this.on('GET', '/api/tags', () => json([]));
		this.on('GET', '/api/items', () => json([]));
		this.on('GET', '/api/settings/field-preferences', () => json(fieldPreferences()));
		this.on('GET', '/api/settings/effective-defaults', () =>
			json({
				...Object.fromEntries(Object.keys(fieldPreferences()).map((key) => [key, ''])),
				default_tag_id: null,
			})
		);
		this.on('GET', '/api/settings/custom-fields', () => json([]));
		this.on('GET', '/api/settings/inventory-schema', () => json({ revision: 0, schema }));
		this.on('POST', '/api/settings/inventory-schema/values', (req) =>
			json({ revision: 0, values: req.postDataJSON().values })
		);
		this.on('GET', '/api/llm/readiness', () =>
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
		const drafts = new Map<
			string,
			{
				id: string;
				revision: number;
				state: Record<string, unknown>;
				photos: { id: string; filename: string; mime: string }[];
			}
		>();
		const files = new Map<string, File>();
		const scope = (req: Request) => (req.headers()['x-group-id'] || 'default') + '/';
		const path = (req: Request) => new URL(req.url()).pathname.slice('/api/drafts/'.length);
		this.on('GET', '/api/packing', () =>
			json({ revision: 0, box_id: null, closed: false, blockers: [] })
		);
		this.on('GET', '/api/drafts', (req) =>
			json(
				[...drafts]
					.filter(([key]) => key.startsWith(scope(req)))
					.map(([, value]) =>
						this.recoverable ? { ...value, confirmed: this.confirmedDraft, jobs: this.jobs } : value
					)
			)
		);
		this.on('POST', '/api/drafts', (req) => {
			const id = String(req.postDataJSON().id);
			const key = scope(req) + id;
			if (!drafts.has(key))
				drafts.set(key, {
					id,
					revision: 0,
					photos: [],
					state: {},
					...(req.postDataJSON().packing_session
						? { packing: { session_id: req.postDataJSON().packing_session, box_id: 'box-2' } }
						: {}),
					...(this.recoverable ? { recovery_version: 1 } : {}),
				});
			return json(drafts.get(key), 201);
		});
		this.on('PUT', /^\/api\/drafts\/[^/]+\/(photos|derived)\/[^/]+$/, async (req) => {
			const body = await new Response(new Uint8Array(req.postDataBuffer()!), {
				headers: { 'Content-Type': req.headers()['content-type'] },
			}).formData();
			const file = body.get('file');
			if (!(file instanceof File)) return json({}, 400);
			const [draftId, kind, id] = path(req).split('/');
			const draft = drafts.get(scope(req) + draftId);
			if (!draft) return json({}, 404);
			files.set(scope(req) + path(req), file);
			const info = { id, filename: file.name, mime: file.type };
			if (kind === 'photos' && !draft.photos.some((photo) => photo.id === id))
				draft.photos.push(info);
			return json(info);
		});
		this.on('GET', /^\/api\/drafts\/[^/]+\/(photos|derived)\/.+$/, async (req) => {
			const file = files.get(scope(req) + path(req).replace(/\/original$/, ''));
			if (!file) return json({}, 404);
			return { status: 200, contentType: file.type, body: Buffer.from(await file.arrayBuffer()) };
		});
		this.on('PATCH', /^\/api\/drafts\/[^/]+$/, (req) => {
			const draft = drafts.get(scope(req) + path(req));
			if (!draft) return json({}, 404);
			const { state, revision } = req.postDataJSON();
			if (draft.revision !== revision) return json({}, 409);
			draft.state = state;
			draft.revision++;
			return json(draft);
		});
		this.on('GET', '/api/llm/profiles', () => json({ profiles: [] }));
		this.on('GET', '/api/chat/health', () =>
			json({ status: 'ok', chat_enabled: true, max_history: 20, approval_timeout_seconds: 300 })
		);
		this.on('GET', '/api/chat/status', () => json({ session_id: 's1', message_count: 0 }));
		this.on('GET', '/api/chat/pending', () => json({ approvals: [] }));
		this.on('POST', '/api/chat/messages', () =>
			sse([
				{ event: 'text', data: { content: 'Hello' } },
				{ event: 'done', data: {} },
			])
		);
		this.on('POST', '/api/login', () =>
			json({
				token: 'fresh-token',
				expires_at: new Date(Date.now() + 3_600_000).toISOString(),
				message: 'ok',
			})
		);
		this.on('POST', '/api/refresh', () =>
			json({
				token: 'refreshed-token',
				expires_at: new Date(Date.now() + 3_600_000).toISOString(),
				message: 'ok',
			})
		);
	}
}

const contextApis = new WeakMap<BrowserContext, MockApi>();

export async function installApi(context: BrowserContext): Promise<MockApi> {
	const existing = contextApis.get(context);
	if (existing) return existing;
	const api = new MockApi(context);
	await api.install();
	contextApis.set(context, api);
	return api;
}
