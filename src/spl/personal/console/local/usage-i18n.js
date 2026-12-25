import {translated} from './ui-copy.js';
/** Open locale registry: missing locales and keys fall back to English. */
const locales = new Map();
export function registerUsageLocale(locale, strings) { locales.set(locale, {...strings}); }
export function usageText(key, fallback, values = {}, locale = globalThis.document?.documentElement?.lang || 'en') {
 const text=translated(fallback,locale) ?? locales.get(locale)?.[key] ?? locales.get(locale.split('-')[0])?.[key] ?? fallback;
 return text.replace(/\{([A-Za-z_]+)\}/g,(_,name)=>String(values[name]??''));
}
export function usageNumber(value, locale=globalThis.document?.documentElement?.lang||'en') { try{return new Intl.NumberFormat(locale).format(value);}catch{return new Intl.NumberFormat('en').format(value);} }
export function usageDate(value, locale=globalThis.document?.documentElement?.lang||'en') { if(!value)return usageText('state.unknown','Unknown');const d=new Date(typeof value==='number'&&value<1e12?value*1000:value);if(!Number.isFinite(d.getTime()))return usageText('state.unknown','Unknown');try{return new Intl.DateTimeFormat(locale,{dateStyle:'medium',timeStyle:'short'}).format(d);}catch{return new Intl.DateTimeFormat('en',{dateStyle:'medium',timeStyle:'short'}).format(d);} }

registerUsageLocale('ru',{
 "usage.sharingOn":"Отправка технической статистики включена",
 "usage.notice.title":"Техническая статистика",
 "usage.notice":"Отправка технической статистики включена. Она помогает улучшать поддержку локальных моделей и рекомендации Hub. Запросы, файлы, код, ответы моделей и секреты не передаются. Отключить отправку можно в настройках.",
 "usage.settings":"Конфиденциальность",
 "usage.dismiss":"Скрыть",
 "hub.taskfirst":"Перед установкой проверьте модели, инструменты, лицензии и разрешения выбранного решения.",
 "hub.sections":"Разделы Hub",
 "hub.browse":"Каталог",
 "hub.trust.title":"Доверенные подписи",
 "hub.export.title":"Опубликовать агента или сценарий",
 "hub.route.publish":"Публикация в Hub",
 "hub.route.trust":"Доверенные подписи Hub",
 "hub.find":"Найти готовое решение",
 "hub.task":"Описание задачи",
 "hub.search":"Искать в Hub",
 "hub.clear":"Сбросить фильтры",
 "hub.filter.kind":"Тип решения",
 "hub.filter.computer":"Для этого компьютера",
 "hub.filter.installed":"Уже установлено",
 "hub.filter.no_downloads":"Без дополнительных загрузок",
 "hub.filters.more":"Дополнительные фильтры",
 "hub.filter.category":"Категория",
 "hub.filter.input_type":"На входе",
 "hub.filter.output_type":"На выходе",
 "hub.filter.sort":"Сортировка",
 "hub.filter.commercial":"Коммерческое использование",
 "hub.option.kind.all":"Все типы",
 "hub.option.kind.workflow":"Сценарии",
 "hub.option.kind.function":"Функции",
 "hub.option.kind.agent":"Агенты",
 "hub.option.kind.adapter":"Адаптеры",
 "hub.local.fit":"Совместимость оценивается на этом компьютере. Данные об оборудовании остаются здесь. Перед запуском понадобится проверка среды.",
 "hub.source":"Источник каталога",
 "hub.origin":"Адрес публичного Hub",
 "hub.performance":"Скорость работы",
 "hub.runtime":"Совместимость со средой",
 "hub.memory":"Оценка памяти",
 "hub.missing.downloads":"Осталось загрузить",
 'navigation.more':'Ещё','navigation.moreSections':'Другие разделы',
 'home.actions':'Быстрые действия','home.customize':'Настроить главную','home.add':'Добавить действие',
 'home.save':'Сохранить','home.cancel':'Отмена','home.chat':'Начать чат','home.run':'Запустить функцию или агента',
 'home.edit.name':'Изменить «{name}»','home.remove.name':'Убрать «{name}» с Главной',
 'home.remove':'Убрать','home.up':'Выше','home.down':'Ниже','home.loading':'Загружаем быстрые действия…',
 'home.type.function':'Функция','home.type.agent':'Агент','home.type.workflow':'Сценарий',
 'home.type.native':'Встроенная задача','home.type.text':'Текст','home.type.process':'Процесс',
 'home.reset':'Вернуть исходные настройки','home.restore':'Восстановить','home.undo':'Отменить',
 'home.search':'Поиск','home.name':'Название','home.all':'Все','home.close':'Закрыть'
});
