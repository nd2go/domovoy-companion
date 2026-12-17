<script lang="ts">
	import { saves, type Candidate, type Receipt } from '$lib/api/confirmation';
	import Button from './Button.svelte';
	let {
		id,
		receipt,
		busy,
		decide,
	}: {
		id: string;
		receipt: Receipt;
		busy: boolean;
		decide: (index: number, choice: Record<string, unknown>, photo?: string) => Promise<void>;
	} = $props();
	let candidates = $state<Record<number, Candidate[]>>({});
	let checking = $state(false);
	let error = $state('');
	async function check(index: number) {
		checking = true;
		error = '';
		try {
			candidates[index] = await saves.candidates(id, index);
		} catch {
			error = 'Could not check Homebox. Continue the save to refresh its status.';
		} finally {
			checking = false;
		}
	}
	function acceptRisk(index: number, attempt?: string, photo?: string) {
		if (
			window.confirm(
				photo
					? 'This photo may already exist in Homebox. Allow a possible duplicate upload?'
					: 'This item may already exist in Homebox. Create another item?'
			)
		)
			void decide(index, { action: photo ? 'retry' : 'create_new', attempt }, photo);
	}
</script>

<section class="mb-4 space-y-3" aria-label="Save progress">
	{#each receipt.rows as row, index (index)}
		<div
			class="space-y-2 rounded-xl border border-neutral-700 bg-neutral-900 p-4 text-body-sm wrap-anywhere"
		>
			<h3 class="font-semibold">{receipt.items[index].name} · {row.status}</h3>
			{#if row.entity_id}<p>Homebox ID {row.entity_id}</p>{/if}
			{#if row.status === 'uncertain'}
				<p>Check whether Homebox already has this item. Search results can be incomplete.</p>
				<div class="flex flex-wrap gap-2">
					<Button variant="secondary" disabled={busy || checking} onclick={() => check(index)}
						>Check Homebox</Button
					>
					<Button
						variant="secondary"
						disabled={busy || checking}
						onclick={() => decide(index, { action: 'defer', attempt: row.attempt })}
						>Decide later</Button
					>
				</div>
				{#if candidates[index]}
					{#each candidates[index] as candidate (candidate.id)}
						<p>
							{candidate.name} ×{candidate.quantity} · {candidate.created_at ?? ''} · {candidate.id}
						</p>
						<Button
							variant="secondary"
							disabled={busy || checking}
							onclick={() =>
								decide(index, {
									action: 'link',
									attempt: row.attempt,
									entity_id: candidate.id,
									fingerprint: candidate.fingerprint,
								})}>Link this item</Button
						>
					{/each}
					<Button
						variant="secondary"
						disabled={busy || checking}
						onclick={() => acceptRisk(index, row.attempt)}>Create another item</Button
					>
				{/if}
			{:else if row.status === 'incomplete'}
				<p>Continue to check the item details and finish the photos.</p>
				{#each row.photos ?? [] as photo, i (photo.photo_id)}
					<p>Photo {i + 1} · {photo.status}</p>
					{#if photo.status === 'uncertain'}
						<p>Check the attachments in Homebox before you choose.</p>
						{#each photo.candidates ?? [] as attachment (attachment)}
							<p>{attachment}</p>
							<Button
								variant="secondary"
								disabled={busy}
								onclick={() =>
									decide(
										index,
										{ action: 'link', attempt: photo.attempt, attachment_id: attachment },
										photo.photo_id
									)}>Link this photo</Button
							>
						{:else}
							<Button
								variant="secondary"
								disabled={busy}
								onclick={() => acceptRisk(index, photo.attempt, photo.photo_id)}
								>Allow another upload</Button
							>
						{/each}
					{/if}
				{/each}
				{#if row.primary}<p>Primary photo · {row.primary}</p>{/if}
			{/if}
		</div>
	{/each}
	{#if error}<p role="alert">{error}</p>{/if}
</section>
