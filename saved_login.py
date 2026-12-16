"""One optional Sber ID refresh token per macOS user."""
from mac_keychain import item


class SavedLogin:
    def __init__(self):
        self.token = None
        self.saved = False
        self.warning = ''

    async def load(self):
        try:
            data = await item('load', 'sber-id')
            self.saved = data is not None
            self.warning = ''
            if self.saved:
                if not data or len(data) > 16384:
                    raise ValueError()
                self.token = data.decode()
            return self.saved
        except (OSError, ValueError):
            self.warning = 'Не удалось прочитать вход из Связки ключей. Проверьте доступ и повторите.'
            return False

    async def save(self):
        if not self.token:
            self.warning = 'Сбер не выдал ключ обновления. Вход действует до остановки Bridge.'
            return
        try:
            await item('save', 'sber-id', self.token.encode())
        except OSError:
            self.warning = 'Не удалось сохранить вход. Проверьте доступ к Связке ключей и повторите.'
        else:
            self.saved = True
            self.warning = ''

    async def refreshed(self, tokens):
        previous, self.token = self.token, tokens.refresh_token
        if self.saved and self.token != previous:
            await self.save()

    async def forget(self):
        try:
            await item('delete', 'sber-id')
        except OSError:
            self.warning = 'Не удалось удалить сохранённый вход. Разрешите доступ к Связке ключей и повторите удаление.'
        else:
            self.saved = False
            self.warning = ''
