import { browser } from '$app/env';

const preference = 'hbc-ui-language';
type Language = 'en' | 'ru';

const russian = {
	'Second language': 'Второй язык',
	'Keep the original above. Add the other language to this item.':
		'Основной текст останется вверху. Перевод сохранится в той же карточке.',
	'Language of the translation': 'Язык перевода',
	'No translation': 'Без перевода',
	'Translated name': 'Название на втором языке',
	'Translated description': 'Описание на втором языке',
	'Clear both translation fields to change the language.':
		'Чтобы сменить язык перевода, очистите оба поля перевода.',
	'An existing field uses a translation key. Your text is unchanged.':
		'Поле для перевода уже занято. Исходный текст сохранён без изменений.',
	'Both languages': 'Оба языка',
	'Show item text in': 'Язык карточек',
	'Extended Fields': 'Дополнительные поля',
	Name: 'Название',
	Description: 'Описание',
	Quantity: 'Количество',
	'Item name': 'Название вещи',
	'Optional description': 'Описание (необязательно)',
	'Check the translation and its length.': 'Проверьте перевод и длину текста.',

	'Interface language': 'Язык интерфейса',
	'Language changes apply only to this browser.': 'Язык меняется только в этом браузере.',
	'This choice will reset when you reload.': 'После перезагрузки выбор сбросится.',
	'Welcome back': 'С возвращением',
	'Sign in to continue to Homebox Companion': 'Войдите в Homebox Companion',
	Login: 'Вход',
	'Sign In': 'Войти',
	'Signing in...': 'Вход…',
	'Loading...': 'Загрузка…',
	'Please enter email and password': 'Введите почту и пароль',
	'Login failed. Please check your credentials.': 'Не удалось войти. Проверьте почту и пароль.',
	Email: 'Электронная почта',
	Password: 'Пароль',
	'Enter your password': 'Введите пароль',
	'Enter your email': 'Введите почту',
	'Hide password': 'Скрыть пароль',
	'Show password': 'Показать пароль',
	Chat: 'Чат',
	Scan: 'Съёмка',
	Settings: 'Настройки',
	'Main navigation': 'Основная навигация',
	'Chat is disabled in demo mode': 'В деморежиме чат отключён',
	'Chat is disabled in demo mode. Self-host your own instance to use this feature.':
		'В деморежиме чат отключён. Для работы с чатом запустите собственный сервер.',
	'Session Expired': 'Сеанс завершён',
	'Please log in again to continue': 'Войдите снова, чтобы продолжить',
	'Signed in successfully': 'Вы вошли в систему',
	'Sign out and return to login page': 'Выйти и вернуться на страницу входа',
	Account: 'Учётная запись',
	'Signed in as': 'Вы вошли как',
	'Sign Out': 'Выйти',
	'Connected using a Homebox API key': 'Подключено с помощью ключа API Homebox',
	'App configuration and information': 'Параметры и сведения о приложении',
	'Try again': 'Попробовать снова',
	'Failed to load settings': 'Не удалось загрузить настройки',
	'Connecting to Homebox…': 'Подключение к Homebox…',
	'Homebox connection failed': 'Не удалось подключиться к Homebox',
	Retry: 'Повторить',
	"You're offline. Some features may not work.":
		'Нет подключения к сети. Часть функций недоступна.',
	'Dismiss notification': 'Закрыть уведомление',
	'View release': 'Открыть выпуск',
	'Click to view release': 'Открыть страницу выпуска',
	'Star on GitHub': 'Отметить звёздочкой на GitHub',
	Star: 'Отметить',
	Select: 'Выбрать',
	'Failed to load collection data. Please try again.':
		'Не удалось загрузить коллекцию. Попробуйте снова.',
	'Update available': 'Доступно обновление',
} as const;

const errors = new Map<string, string>([
	[
		'Connection timed out. Check if server is reachable.',
		'Время ожидания истекло. Проверьте доступность сервера.',
	],
	[
		'Connection refused. Please check if Homebox is running and the port is correct.',
		'Сервер отклонил подключение. Проверьте, запущен ли Homebox и верно ли указан порт.',
	],
	[
		'SSL/TLS error. Please check if the server URL protocol (http/https) is correct.',
		'Ошибка SSL/TLS. Проверьте протокол в адресе сервера (http/https).',
	],
	[
		'Network unreachable. Please check your network connection and server address.',
		'Сеть недоступна. Проверьте подключение и адрес сервера.',
	],
	[
		'Cannot connect to Homebox server. Please check your network and server configuration.',
		'Не удалось подключиться к Homebox. Проверьте параметры сети и сервера.',
	],
	[
		'Cannot connect to Homebox server. The server address could not be resolved. Please verify the HBC_HOMEBOX_URL is correct.',
		'Не удалось найти сервер Homebox по имени. Проверьте HBC_HOMEBOX_URL.',
	],
	['Homebox connection timed out. Please retry.', 'Homebox не ответил вовремя. Попробуйте снова.'],
	['Homebox is unavailable. Please retry.', 'Homebox недоступен. Попробуйте снова.'],
	[
		'Homebox returned an invalid connection response.',
		'Homebox вернул неверный ответ при подключении.',
	],
	['Homebox returned an invalid response.', 'Homebox вернул неверный ответ.'],
	[
		'Homebox denied access to the requested collection.',
		'Homebox отказал в доступе к выбранной коллекции.',
	],
	['Invalid email or password.', 'Неверная почта или пароль.'],
	['Unable to connect to Homebox', 'Не удалось подключиться к Homebox'],
	['Homebox is unavailable', 'Homebox недоступен'],
	['The configured Homebox API key was rejected.', 'Homebox отклонил ключ API.'],
	['The configured Homebox API key is malformed.', 'Неверный формат ключа API Homebox.'],
	[
		'Companion returned an invalid authentication configuration',
		'Companion вернул неверные параметры входа.',
	],
	[
		'Homebox returned an invalid connection response',
		'Homebox вернул неверный ответ при подключении.',
	],
]);

function initialLanguage(): Language {
	if (!browser) return 'en';
	try {
		const saved = localStorage.getItem(preference);
		if (saved === 'en' || saved === 'ru') return saved;
	} catch {
		// A browser can block local storage.
	}
	return navigator.language.toLowerCase().split('-')[0] === 'ru' ? 'ru' : 'en';
}

let language = $state<Language>(initialLanguage());
let temporary = $state(false);

export const uiLanguage = {
	get current() {
		return language;
	},
	get temporary() {
		return temporary;
	},
	select(value: Language) {
		language = value;
		try {
			localStorage.setItem(preference, value);
			temporary = false;
		} catch {
			temporary = true;
		}
	},
};

export function t(text: keyof typeof russian): string {
	return language === 'ru' ? russian[text] : text;
}

export function translatedError(message: string) {
	if (!message || language === 'en') return message;
	return errors.get(message) ?? message;
}
