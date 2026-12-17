<script lang="ts">
	import { ApiError, request } from '$lib/api/client';
	import { createUuidV4 } from '$lib/utils/uuid';
	import { scanWorkflow as workflow } from '$lib/workflows/scan.svelte';
	import { locationStore } from '$lib/stores/locations.svelte';
	import { locationNavigator } from '$lib/services/locationNavigator.svelte';
	import { collectionStore } from '$lib/stores/collection.svelte';
	import { authStore } from '$lib/stores/auth.svelte';
	import Button from './Button.svelte';

	type Blocker = { draft_id?: string; entity_id?: string; index?: number; status: string };
	type Snapshot = {
		revision: number;
		session_id: string | null;
		box_id: string | null;
		box_name?: string;
		closed: boolean;
		location?: { name: string; id: string };
		blockers: Blocker[];
		operation_id?: string;
	};
	let {
		choose = false,
		onFinished,
		canFinish = false,
	}: { choose?: boolean; onFinished?: () => void; canFinish?: boolean } = $props();
	let current = $state<Snapshot | null>(null);
	let busy = $state(false);
	let warning = $state('');
	let blockers = $state<Blocker[]>([]);
	let reopen = $state<string | null>(null);
	let parent = $derived(workflow.state.parentItemId);
	let name = $derived(workflow.state.parentItemName);
	let pinned = $derived(workflow.packingSession);
	let here = $derived(!!current?.box_id && !current.closed && current.session_id === pinned);
	let context = $derived(JSON.stringify([authStore.contextId, collectionStore.selectedId]));
	let refresh = $state(0);
	export function ready() {
		return current !== null && !busy;
	}
	export function canCapture() {
		return ready() && (pinned ? here : !current?.box_id || current.closed);
	}
	let destination = $derived(
		locationStore.flatList.find((item) => item.location.id === current?.location?.id)
	);

	$effect(() => {
		void refresh;
		const scope = context;
		const controller = new AbortController();
		current = null;
		warning = '';
		busy = false;
		blockers = [];
		reopen = null;
		request<Snapshot>('/packing', { signal: controller.signal })
			.then((value) => {
				if (scope === context && !controller.signal.aborted) current = value;
			})
			.catch(() => {
				if (scope === context && !controller.signal.aborted)
					warning = 'Could not check the current box.';
			});
		return () => controller.abort();
	});

	function useCurrent() {
		if (!current?.box_id || !current.session_id || !current.box_name || current.closed) return;
		if (destination) locationNavigator.selectLocation(destination.location, destination.path);
		else if (current.location)
			locationNavigator.selectLocation(current.location, current.location.name);
		else if (parent !== current.box_id) return;
		workflow.setParentItem(current.box_id, current.box_name, current.session_id);
		warning = '';
	}

	async function change(action: 'select' | 'reopen' | 'finish') {
		const box = action === 'finish' ? current?.box_id : parent;
		if (!current || !box || busy) return;
		const scope = context;
		busy = true;
		warning = '';
		blockers = [];
		reopen = null;
		const op = createUuidV4();
		try {
			const value = await request<Snapshot>('/packing', {
				method: 'POST',
				body: JSON.stringify({ action, box_id: box, revision: current.revision, operation_id: op }),
			});
			if (scope !== context || value.operation_id !== op) return;
			current = {
				...value,
				box_name: action === 'finish' ? current.box_name : (name ?? undefined),
			};
			if (action === 'finish') {
				if (workflow.packingSession === value.session_id) workflow.clearParentItem();
				onFinished?.();
			} else if (parent === box && value.session_id && name)
				workflow.setParentItem(box, name, value.session_id);
		} catch (error) {
			if (scope !== context) return;
			const info =
				error instanceof ApiError
					? (error.data as { detail?: { reason?: string; blockers?: Blocker[] } })?.detail
					: undefined;
			warning = info?.reason ?? 'Check the current box before you try again.';
			blockers = info?.blockers ?? [];
			if (warning === 'Reopen a closed box before packing') reopen = box;
			try {
				const latest = await request<Snapshot>('/packing');
				if (scope === context) current = latest;
			} catch {
				if (scope === context) current = null;
			}
		} finally {
			if (scope === context) busy = false;
		}
	}
</script>

{#if pinned || (choose && (current?.box_id || parent || warning))}
	<section
		aria-label="Packing box"
		class="mb-4 w-full min-w-0 space-y-2 rounded-xl border border-primary-500/30 bg-primary-500/10 p-3 text-body-sm"
	>
		{#if pinned}
			<p class="font-semibold wrap-break-word text-primary-400">Packing · {name}</p>
			<p class="wrap-break-word text-neutral-200">{workflow.state.locationPath} / {name}</p>
			{#if current && !here}<p>This draft keeps its original box.</p>{/if}
		{:else if current?.box_id}
			<p class="wrap-break-word text-neutral-200">
				{current.closed ? 'Closed box' : 'Current box'} · {current.box_name ?? current.box_id}
			</p>
			{#if !current.closed && (current.location || current.box_id === parent)}
				<Button variant="secondary" full disabled={busy} onclick={useCurrent}
					>Use current box</Button
				>
			{/if}
		{/if}
		{#if choose && parent && !here && current}
			{#if reopen === parent || (current.closed && current.box_id === parent)}
				<Button variant="secondary" full disabled={busy} onclick={() => change('reopen')}
					>Reopen {name}</Button
				>
			{:else}
				<Button variant="secondary" full disabled={busy} onclick={() => change('select')}
					>Pack in {name}</Button
				>
			{/if}
		{/if}
		{#if (here && (choose || canFinish)) || (choose && !pinned && current?.box_id && !current.closed)}
			<Button variant="ghost" full disabled={busy} onclick={() => change('finish')}
				>Finish box</Button
			>
		{/if}
		{#if warning}<div role="alert" class="wrap-break-word text-neutral-100">
				<p>{warning}</p>
				{#if !current}
					<Button variant="secondary" full disabled={busy} onclick={() => refresh++}
						>Check box again</Button
					>
				{/if}
				{#each blockers as row (row)}
					<p>
						{row.draft_id ? 'Draft ' + row.draft_id.slice(0, 8) : row.entity_id}{row.index !==
						undefined
							? ' · Item ' + (row.index + 1)
							: ''} · {row.status}
					</p>
				{/each}
			</div>{/if}
	</section>
{/if}
