<script lang="ts">
	import { t } from '$lib/stores/language.svelte';
	import LanguageSwitch from '$lib/components/LanguageSwitch.svelte';
	import {
		editTranslation,
		hasTextConflict,
		translation,
		type TextLanguage,
	} from '$lib/utils/itemLanguage';
	let {
		fields,
		onChange,
	}: { fields?: Record<string, string> | null; onChange: (value: Record<string, string>) => void } =
		$props();
	const saved = $derived(translation(fields));
	let selected = $state<TextLanguage | ''>('');
	const language = $derived(saved?.language ?? selected);
	function change(field: 'name' | 'description', value: string) {
		if (language) {
			selected = language;
			onChange(editTranslation(fields, language, field, value));
		}
	}
</script>

<section class="space-y-3 rounded-xl border border-neutral-700 bg-neutral-900 p-3">
	<h3 class="font-semibold text-neutral-100">{t('Second language')}</h3>
	{#if hasTextConflict(fields)}
		<p class="text-body-sm text-warning-400" role="alert">
			{t('An existing field uses a translation key. Your text is unchanged.')}
		</p>
	{:else}
		<p class="text-body-sm text-neutral-400">
			{t('Keep the original above. Add the other language to this item.')}
		</p>
		<label for="translation-language" class="label">{t('Language of the translation')}</label>
		<select
			id="translation-language"
			class="input"
			value={language}
			disabled={!!saved}
			onchange={(e) => {
				const code = e.currentTarget.value;
				selected = code === 'en' || code === 'ru' ? code : '';
			}}
		>
			<option value="">{t('No translation')}</option>
			<option value="ru" lang="ru">Русский</option>
			<option value="en" lang="en">English</option>
		</select>
		{#if language}
			<div>
				<label for="translation-name" class="label"
					>{t('Translated name')} · {language.toUpperCase()}</label
				>
				<input
					id="translation-name"
					type="text"
					class="input"
					lang={language}
					maxlength="255"
					value={saved?.name ?? ''}
					oninput={(event) => change('name', event.currentTarget.value)}
				/>
			</div>
			<div>
				<label for="translation-description" class="label"
					>{t('Translated description')} · {language.toUpperCase()}</label
				>
				<textarea
					id="translation-description"
					class="input"
					rows="3"
					lang={language}
					maxlength="500"
					value={saved?.description ?? ''}
					oninput={(event) => change('description', event.currentTarget.value)}></textarea>
			</div>
			{#if saved}
				<p class="text-caption text-neutral-400">
					{t('Clear both translation fields to change the language.')}
				</p>
			{/if}
			<div class="space-y-1">
				<p class="text-body-sm text-neutral-300">{t('Interface language')}</p>
				<LanguageSwitch />
			</div>
		{/if}
	{/if}
</section>
