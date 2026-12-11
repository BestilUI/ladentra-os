# U0-1A manifest-v1 fixtures (SYNTHETIC, TEST-ONLY)

Спецификация: `docs/u0-manifest-v1.md`. Всё здесь — синтетика для
автономных проверок формата: компоненты — крошечные текстовые заглушки
(не образы), ключи Ed25519 сгенерированы для тестов и помечены TEST-ONLY.
**Эти ключи не являются release-ключами и никогда не должны доверяться
production-системой.** Приватные тестовые ключи лежат в репозитории
осознанно (только для воспроизводимости векторов).

## Структура

- `keys/test-key-1.{pub,private}.pem` — «доверенный» тестовый ключ
  (key_id `test-key-1`); в валидаторе fixtures доверяется только он.
- `keys/untrusted-key-1.{pub,private}.pem` — посторонний тестовый ключ
  (для wrong-key/unknown-key кейсов; в доверенный keyring не входит).
- `fixtures/<case>/` — bundle по 5 файлов (см. кейсы в CHECKPOINT U0-1A
  и в выводе валидатора). Кейс `symlink-component` — настоящий symlink.

## Различение типов кейсов

- **Подписанные test vectors**: `valid-ext4-console`,
  `valid-btrfs-zstd-ladentra` — валидная подпись тест-ключом + валидная схема.
- **Schema fixtures**: манифест подписан валидно, но нарушает ровно одно
  правило схемы/парсинга — доказывает, что отказ даёт именно схема, а не подпись.
- **Signature/component fixtures**: нарушение подписи, ключа, размера,
  SHA-256, состава файлов или политики counter/profile.

Политики replay/pending/profile проверяются валидатором на тех же
bundle с разными локальными параметрами (accepted/pending/local profile) —
отдельных файлов для них не нужно.

## Регенерация и проверка (без VM/сети)

```sh
python3 build/u0/1a/make_fixtures.py        # пересоздаёт ключи и bundles
python3 build/u0/1a/validate_fixtures.py    # 37/37 expected outcomes
```

Регенерация создаёт **новые** тестовые ключи и потому новые подписи;
коммитить надо связку ключи+fixtures одним изменением.
