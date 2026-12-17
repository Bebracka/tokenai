from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

ERRORS={
 "restricted":("Access restricted.","Доступ ограничен."),
 "not_found":("Not found or no access.","Не найдено или нет доступа."),
 "invalid_input":("Invalid or too long. Check the expected format.","Неверный формат или слишком длинное значение."),
 "invalid_key":("OpenRouter key invalid or refused. The old key was not changed.","OpenRouter не принял ключ. Старый ключ не изменён."),
 "key_required":("Add your OpenRouter key in Settings.","Добавь ключ OpenRouter в настройках."),
 "key_unavailable":("The key cannot be decrypted; re-enter it in Settings.","Ключ не удалось расшифровать. Введи его заново в настройках."),
 "invalid_model":("That ID does not match a text model in OpenRouter.","Такой ID текстовой модели не найден в OpenRouter."),
 "model_required":("Select an OpenRouter text model in Settings.","Выбери текстовую модель OpenRouter в настройках."),
 "credits":("OpenRouter credits are insufficient.","На OpenRouter недостаточно средств."),
 "provider_down":("OpenRouter could not answer. Check the model, key, and service status.","OpenRouter не ответил. Проверь модель, ключ и статус сервиса."),
 "provider_limit":("OpenRouter rate limit. Wait and try again.","Лимит OpenRouter. Подожди и повтори."),
 "empty_response":("The provider returned no text.","Провайдер не вернул текст."),
 "agent_limit":("You reached your plan’s agent limit.","Достигнут лимит агентов твоего тарифа."),
 "memory_limit":("This agent has 500 memories. Clear some before adding more.","У агента 500 записей памяти. Удали лишние перед добавлением."),
 "document_limit":("This agent has 25 documents. Remove one first.","У агента 25 документов. Сначала удали один."),
 "document_large":("Document too large: 1 MB, 30 PDF pages, 34,000 extracted characters.","Файл слишком большой: до 1 МБ, 30 страниц PDF и 34 000 знаков текста."),
 "document_format":("Cannot read this file. Use TXT, UTF-8 Markdown/JSON, or an unencrypted text PDF.","Файл не прочитан. Подойдут TXT, Markdown/JSON в UTF-8 или незашифрованный текстовый PDF."),
 "document_empty":("No extractable text. Scanned PDFs need OCR first.","Текст не найден. Для сканов PDF сначала нужно распознавание текста."),
 "document_duplicate":("This file is already in this agent’s knowledge base.","Этот файл уже есть в базе агента."),
 "secret_input":("A credential-like string was blocked. Rotate exposed credentials.","Строка, похожая на секретный ключ, заблокирована. Перевыпусти ключ, если он был раскрыт."),
 "premium_required":("This feature requires Premium.","Эта функция доступна в Premium."),
 "rate_limit":("Too many requests. Wait and try again.","Слишком много запросов. Подожди и повтори."),
 "token_limit":("Revoke an existing token first (maximum five per agent).","Отзови старый токен: максимум пять на агента."),
 "busy":("A response is already being generated in this chat.","В этом чате уже готовится ответ."),
 "safety":("This content cannot be processed or published.","Этот контент нельзя обработать или опубликовать."),
 "publication_hidden":("This listing has been removed. Contact the administrator to relist.","Публикация снята. Для восстановления обратись к администратору."),
 "category_locked":("Keep the existing listing category for its next version.","Для новой версии выбери категорию текущей публикации."),
 "already_pending":("A version is already waiting for moderation.","Одна версия уже ждёт модерации."),
 "already_imported":("You already have an independent copy.","У тебя уже есть независимая копия."),
 "own_listing":("This action isn't available on your own listing.","Это действие недоступно для своей публикации."),
 "must_use_first":("Import and use the agent before rating it.","Сначала импортируй агента и пообщайся с ним."),
 "generic":("Something went wrong. No secrets were printed. Try again.","Что-то пошло не так. Секреты не выводились. Попробуй ещё раз."),
}
KINDS={
 "fact":("Fact","Факт"),"rule":("Behavioral rule","Правило"),"preference":("Preference","Предпочтение"),
 "personality":("Personality","Личность"),"example":("Q&A / dialogue","Вопрос–ответ / диалог"),
 "correction":("Correction","Исправление"),"candidate":("Awaiting approval","Ждёт одобрения"),
}
FIELDS={
 "name":("Name","Имя"),"description":("Description","Описание"),"emoji":("Emoji","Эмодзи"),"language":("Response language","Язык ответов"),
 "personality":("Personality","Личность"),"style":("Style","Стиль"),"instructions":("Instructions","Инструкции"),"creativity":("Creativity 0–1.5","Креативность 0–1,5"),
 "response_tokens":("Reply limit 64–1600 tokens","Лимит ответа 64–1600 токенов"),"model":("Change model","Сменить модель"),
}
CATS={"Programming":"Программирование","Education":"Образование","Business":"Бизнес","Science":"Наука","Entertainment":"Развлечения",
      "Writing":"Тексты","Productivity":"Продуктивность","Languages":"Языки","Other":"Другое"}


def tr(lang,en,ru):
    return ru if lang=="ru" else en


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=str(label)[:63],callback_data=data) for label,data in row] for row in rows if row])


def cancel(lang,back="home"):
    return kb([(tr(lang,"Cancel","Отмена"),back)])


def home(lang):
    return kb(
      [(tr(lang,"Create AI","Создать ИИ"),"create"),(tr(lang,"My AI Agents","Мои агенты"),"agents:0")],
      [(tr(lang,"Continue Chat","Продолжить чат"),"continue")],
      [(tr(lang,"Explore Marketplace","Маркетплейс"),"market"),(tr(lang,"Leaderboard","Рейтинг"),"board")],
      [(tr(lang,"API & Integrations","API и интеграции"),"api"),(tr(lang,"Settings","Настройки"),"settings")],
      [(tr(lang,"Premium","Премиум"),"premium"),(tr(lang,"Help","Помощь"),"help")])


def sections(lang,a):
    h=a.id.hex
    return kb(
      [(tr(lang,"Chat","Чат"),"chat:"+h),(tr(lang,"Teach","Обучить"),"teach:"+h)],
      [(tr(lang,"Knowledge base","Документы"),"docs:"+h+":0"),(tr(lang,"Memory","Память"),"mem:"+h+":0")],
      [(tr(lang,"Settings","Настройки"),"cfg:"+h),(tr(lang,"Statistics","Статистика"),"stats:"+h)],
      [(tr(lang,"Rename","Переименовать"),"edit:"+h+":name"),(tr(lang,"Change model","Сменить модель"),"edit:"+h+":model")],
      [(tr(lang,"Duplicate settings","Копировать настройки"),"dup:"+h),(tr(lang,"Publish","Опубликовать"),"publish:"+h)],
      [(tr(lang,"Export","Экспорт"),"export:"+h),(tr(lang,"Reset memory & chat","Сброс памяти и чата"),"ask:reset:"+h)],
      [(tr(lang,"Delete","Удалить"),"ask:delete:"+h),(tr(lang,"My agents","Мои агенты"),"agents:0")])


def response(lang,aid,mid):
    h=aid.hex
    return kb([(tr(lang,"Good","Хорошо"),f"vote:1:{mid}"),(tr(lang,"Bad","Плохо"),f"vote:-1:{mid}"),
         (tr(lang,"Correct","Исправить"),f"correct:{h}:{mid}")],
         [(tr(lang,"Remember this","Запомнить"),f"remember:{h}:{mid}"),
          (tr(lang,"Regenerate","Перегенерировать"),f"redo:{h}:{mid}"),
          (tr(lang,"Agent","Агент"),"agent:"+h)])
