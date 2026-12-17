<script lang="ts">
	import { t, uiLanguage } from '$lib/stores/language.svelte';
	const languages = ['ru', 'en'] as const;
</script>

<div
	class="inline-flex rounded-xl border border-neutral-700 bg-neutral-900 p-1"
	role="group"
	aria-label={t('Interface language')}
>
	{#each languages as code (code)}
		{@const russian = code === 'ru'}
		<button
			type="button"
			lang={code}
			aria-pressed={uiLanguage.current === code}
			onclick={() => uiLanguage.select(code)}
			class="min-h-touch rounded-lg px-4 text-body-sm font-medium transition-colors focus-visible:ring-2 focus-visible:ring-primary-400 {uiLanguage.current ===
			code
				? 'bg-primary-600 text-neutral-100'
				: 'text-neutral-300 hover:bg-neutral-800'}">{russian ? 'Русский' : 'English'}</button
		>
	{/each}
</div>
{#if uiLanguage.temporary}
	<p role="status" class="mt-2 text-body-sm text-warning-400">
		{t('This choice will reset when you reload.')}
	</p>
{/if}
