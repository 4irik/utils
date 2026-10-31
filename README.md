# utils

Утилиты для моей системы. Каждый каталог в корне — отдельная утилита со своим кодом и зависимостями.

## Утилиты

- [`tg_post`](tg_post/bin/post.py) — пост в Telegram из markdown-файла через GnomeGram. Картинки из `![](path)` уходят одним альбомом, `**жирный**` остаётся жирным.

  ```
  post.py CHAT [CHAT ...] MARKDOWN
  ```

  `CHAT` — id чата, `@username` или `избранное`.

## Установка

Корень репозитория — каталог Stow, каждый каталог утилиты — пакет. Скрипт лежит в `bin/` этого пакета и появляется в `~/.local/bin`. Цель записана в [`.stowrc`](.stowrc).

Из корня репозитория:

```
just install
just install tg_post
just uninstall
just uninstall tg_post
```

Без имени `install` ставит все пакеты, `uninstall` убирает все.
