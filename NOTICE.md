# NOTICE

Sovereign Shell (repository name: jarvis-local-shell; the name Jarvis is a former working name)
Copyright 2026 Tony Kiran
Licensed under the Apache License, Version 2.0 (see LICENSE).

## Third-party components / сторонние компоненты (проверьте перед публикацией)

Проект использует чужие библиотеки и модели. Их лицензии остаются за авторами. Это шаблон, не юридическая консультация.

| Компонент | Зачем | Лицензия (проверьте актуальную) |
|---|---|---|
| Vosk (+ модель) | распознавание речи | Apache-2.0 (модель смотрите на странице модели) |
| faster-whisper | голосовые из Telegram | MIT |
| Piper (piper-tts, + голоса) | озвучка (необязательно) | piper-tts 1.8: GPL-3.0-or-later (поэтому не в ядре, ставится отдельно); у каждого ГОЛОСА своя лицензия (есть CC BY-NC-SA, только личное использование): проверьте перед распространением |
| llama.cpp / KoboldCpp | локальные модели | MIT / AGPL-3.0 (KoboldCpp не включайте в сборку, только ссылка) |
| Qwen и др. GGUF-модели | умный режим | у каждой модели своя (часто Apache-2.0 или специальная); не распространяйте файлы |
| psutil, numpy, requests | служебное | BSD / BSD / Apache-2.0 |
| PySide6 (Qt) | окна и панели (НЕ входит в ядро) | LGPL-3.0: при распространении сборки нужны тексты лицензий и замена библиотек Qt пользователем |
| LibreHardwareMonitor | датчики | MPL-2.0 (не включать, только ссылка) |
| pygame | звук | LGPL-2.1 |
| Голоса Piper ru_RU denis / dmitri | предзаписанные фразы в «Коробке» | CC0 по карточкам моделей; dmitri дообучен от базы Hi-Fi TTS (CC BY 4.0, нужна атрибуция): проверьте карточки перед распространением |

Полный рабочий список: THIRD_PARTY_LICENSES.md.
