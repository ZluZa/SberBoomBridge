"""One text question per request. No tools, device context or transcripts."""
import os
import re
import httpx

PROMPT = ('Ответь на русском, кратко и естественно для чтения вслух. '
          'До 600 символов, без разметки, ссылок и эмодзи. У тебя нет доступа к устройствам.')


class AnswerError(Exception):
    pass


async def answer(question, provider, key='', model=''):
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 2000:
        raise AnswerError('Введите вопрос до 2000 символов.')
    if provider == 'openai':
        token = key or os.getenv('OPENAI_API_KEY', '')
        if not isinstance(token, str) or not re.fullmatch(r'[!-~]{10,512}', token):
            raise AnswerError('Для OpenAI нужен ключ API.')
        url = 'https://api.openai.com/v1/responses'
        headers = {'Authorization': 'Bearer ' + token}
        payload = dict(model='gpt-4.1-mini', input=question, instructions=PROMPT,
                       store=False, max_output_tokens=350)
    elif provider == 'ollama':
        if not isinstance(model, str) or not re.fullmatch(r'[\w.:-]{1,100}', model) or 'cloud' in model.lower():
            raise AnswerError('Укажите имя установленной локальной модели Ollama.')
        url = 'http://127.0.0.1:11434/api/generate'
        headers = {}
        payload = dict(model=model, prompt=question, system=PROMPT,
                       stream=False, options={'num_predict':350})
    else:
        raise AnswerError('Выберите модель.')
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
        if provider == 'openai':
            result = ' '.join(chunk['text'] for item in data['output'] if item['type']=='message'
                              for chunk in item['content'] if chunk['type']=='output_text')
        else:
            result = data['response']
        if isinstance(result, str) and result.strip():
            return result.strip()[:1000]
    except httpx.HTTPStatusError as e:
        raise AnswerError(f'Сервис модели вернул HTTP {e.response.status_code}. Проверьте доступ и модель.') from None
    except httpx.RequestError:
        raise AnswerError('Нет ответа. Проверьте подключение к OpenAI или запуск Ollama на Mac.') from None
    except (KeyError, ValueError, TypeError):
        pass
    raise AnswerError('Модель не вернула текст.')
