# U0-1A — формат пакета атомарного обновления, bundle v1 (DRAFT)

**Статус: DRAFT-спецификация формата v1.** Production verifier — отдельная
задача U0-1B (Rust). Этот документ не является ADR и не реализует verifier,
updater, запись слотов или активацию. Синтетические тестовые ключи в
fixtures — **не** release-ключи; реальные release-ключи в этой задаче не
создавались.

Основания: `docs/u0-design.md` §3/§7 (с учётом решений архитектора в
задании U0-1A), ADR-009 инварианты 1/3/4/6, ADR-011 (профили root).

## 1. Структура bundle

Bundle — каталог, содержащий **ровно пять регулярных файлов**:

| Файл | Содержимое |
|---|---|
| `manifest.json` | Подписанный манифест (§2), UTF-8, ≤ 16384 байт |
| `manifest.sig` | Сырая Ed25519-подпись, ровно 64 байта (§3) |
| `usr.erofs` | Образ EROFS слота (data) |
| `usr-verity.raw` | Hash-дерево + superblock verity (hash-раздел) |
| `ladentra.efi` | UKI версии (под каким именем публиковать — решает installer; counted-имя не часть bundle) |

Правила: **один bundle = один точный системный профиль**
(`rootfs_profile` + `environment_profile` из манифеста). Варианты UKI
внутри bundle запрещены — другой профиль означает другой bundle.
Подкаталоги, лишние файлы, отсутствующие файлы, symlinks и нерегулярные
файлы запрещены. Имена файлов фиксированы; путь компоненту задаёт только
манифест через поле `name` из закрытого множества (§2) — traversal-пути
отвергаются на уровне схемы.

## 2. Манифест v1

### 2.1. Полный пример

```json
{
  "schema_version": 1,
  "version_id": "0.1.0",
  "release_counter": 42,
  "architecture": "x86-64",
  "rootfs_profile": "ext4",
  "environment_profile": "console",
  "usrhash": "7c06dc6a8a8b77f5e3047f9d05efb58ba626be23c049a0c090fd9028409c7258",
  "signing_key_id": "test-key-1",
  "components": [
    {"name": "usr.erofs", "size_bytes": 212, "sha256": "3cbd047941bc4b34667e622144ee37638523fc25ae47530f678b4c36408a31c1"},
    {"name": "usr-verity.raw", "size_bytes": 216, "sha256": "1eb37336bfdcf053d3eec629a5f57adc0d02920c2c28a264b3c74188287b68dc"},
    {"name": "ladentra.efi", "size_bytes": 204, "sha256": "e1832cbf02b0eaddcb10ad7f6f4b8ebae900cfe8bcbbf1c2c2972532653f140b"}
  ],
  "state_compatibility": {
    "state_schema_min_readable": 1,
    "state_schema_target": 1,
    "rollback_compatible_with_previous": true
  }
}
```

Пример выше — fixture `valid-ext4-console` (размеры синтетические).
`version_id` — человеческая версия; **порядок по `version_id` нигде не
используется**, анти-replay — только `release_counter`.

### 2.2. Поля верхнего уровня (все обязательны, неизвестные запрещены)

| Поле | Тип | Ограничения |
|---|---|---|
| `schema_version` | int | ровно `1`; иное значение → `E_SCHEMA_UNSUPPORTED` |
| `version_id` | string | `MAJOR.MINOR.PATCH[-pre][+build]`, длина ≤ 64 (§5) |
| `release_counter` | int | 1 … 2⁶⁴−1; монотонный, §8 |
| `architecture` | string | enum: `x86-64` |
| `rootfs_profile` | string | enum: `ext4` \| `btrfs` \| `btrfs-zstd` (§6) |
| `environment_profile` | string | enum: `console` \| `ladentra` (§6) |
| `usrhash` | string | `^[0-9a-f]{64}$` |
| `signing_key_id` | string | `^[a-z0-9][a-z0-9_-]{0,63}$`; выбирает ключ из доверенного keyring (§3) |
| `components` | array | ровно 3 записи, имена — множество {`usr.erofs`,`usr-verity.raw`,`ladentra.efi`}, каждая один раз |
| `state_compatibility` | object | §4 |

Запись компонента — объект ровно из полей `name` (string из множества
выше; `/`, `\`, ведущая `.` запрещены), `size_bytes` (int 1 … 2⁶⁴−1),
`sha256` (`^[0-9a-f]{64}$`).

## 3. Подпись и модель доверия

- Алгоритм: **Ed25519**. `manifest.sig` — сырая 64-байтная подпись
  (без PEM/DER-обёрток) **по точным исходным байтам `manifest.json`**.
- **Повторная JSON-сериализация перед проверкой запрещена**: верифицируется
  ровно тот байтовый поток, что прочитан из файла (пробелы, порядок ключей,
  завершающий `\n` — часть подписанного объекта). Генератор обязан
  подписывать финальные байты файла.
- Публичный ключ берётся **из независимо полученного доверенного keyring**
  вызывающей стороны по `signing_key_id`. Ключ, приложенный к bundle,
  не существует в формате и не может стать доверенным по факту наличия.
  Неизвестный `signing_key_id` → `E_KEY_UNKNOWN`.
- Bundle не содержит ключа; keyring живёт в установленной системе
  (в `/usr` активного образа — механика U0-1B) и/или в локальной политике.
- Ротация/отзыв: отзыв ключа — отдельная доверенная политика keyring
  (запись ключа помечается отозванной; подпись отозванным ключом →
  `E_KEY_REVOKED`), а не только ограничение counter. Дополнительно keyring
  несёт доверенный порог `counter_floor`: манифест с
  `release_counter < counter_floor` отвергается (`E_COUNTER_BELOW_FLOOR`)
  после проверки подписи. Автоматическая ротация и production enrollment
  ключей verifier'ом не реализуются. Dev/test `signing_key_id` в
  release-keyring не присутствуют и потому production-верификатором
  отвергаются как unknown.

## 4. Совместимость состояния

`state_compatibility` — ровно три поля:

| Поле | Тип | Смысл |
|---|---|---|
| `state_schema_min_readable` | int 0…2⁶⁴−1 | Минимальная версия схемы состояния, которую версия ОС умеет читать |
| `state_schema_target` | int 0…2⁶⁴−1 | Версия схемы после применения обновления; обязано быть ≥ min_readable |
| `rollback_compatible_with_previous` | bool | Совместимо ли состояние после обновления с предыдущей рабочей версией |

Политика начального U0 (исправление U0-1B): изменение версии схемы
состояния запрещено. Verifier получает текущую локальную схему и требует:
`state_schema_target` **равен** текущей локальной схеме;
`state_schema_min_readable` ≤ текущей;
`rollback_compatible_with_previous` = `true`. Любое несоответствие →
`E_STATE_INCOMPATIBLE`. Реальная совместимость состояния проверяется
позднее runtime-испытаниями (U0-5); verifier проверяет только равенства.
Семантика восстановления после прерывания миграции — U0-5.

## 5. Строгий парсинг

- Размер `manifest.json` ≤ **16384 байт** (проверка по `fstat` до чтения
  с лимитом); больше → `E_MANIFEST_TOO_LARGE`.
- Кодировка строго UTF-8; BOM (EF BB BF) отвергается → `E_UTF8`.
- JSON: дублирующиеся ключи на любом уровне → `E_JSON_DUPLICATE_FIELD`
  (парсер обязан детектить дубли, а не «последний выигрывает»);
  битый JSON / trailing garbage → `E_JSON_MALFORMED`; верхнеуровневый
  не-объект → `E_FIELD_TYPE`.
- Числа: плавающие (`1.0`, `1e3`) и константы (`NaN`) → `E_FIELD_TYPE`.
  Целые поля обязаны быть JSON-целыми в заданных диапазонах; переполнение
  (>2⁶⁴−1) → `E_FIELD_VALUE`. Типы проверяются строго: bool не есть int,
  строка ≠ число, null недопустим нигде.
- Enum/паттерны вне значений → `E_FIELD_VALUE`; `schema_version ≠ 1` →
  `E_SCHEMA_UNSUPPORTED` до остальных семантических проверок значений.
- Неизвестное поле → `E_FIELD_UNKNOWN`; отсутствие обязательного →
  `E_FIELD_MISSING`. Расширение формата — только bump `schema_version`.

## 6. Реестры профилей

- `rootfs_profile`: `ext4`, `btrfs`, `btrfs-zstd` (ADR-011).
- `environment_profile`: `console` — единственное квалифицированное для
  установки окружение начального U0. `ladentra` (будущее собственное
  окружение, без слова Desktop) допустимо в enum и в синтетических schema
  fixtures, но **не считается квалифицированным профилем для установки**:
  verifier отвергает его `E_ENVIRONMENT_UNSUPPORTED` независимо от
  совпадения с локальным профилем. Альтернативные окружения не реализуются.
- Реестры расширяются добавлением значений политикой verifier'а без
  изменения базовой схемы; неизвестное значение всегда reject
  (`E_FIELD_VALUE`), молчаливая замена профиля запрещена (§8 mismatch).

## 7. Конвейер валидации и коды отказа

Порядок фиксирован (fixtures привязаны к коду ровно одного нарушения):

1. **Структура bundle** — каталог существует; состав имён ровно из пяти
   файлов → иначе `E_BUNDLE_STRUCTURE`; каждый — регулярный файл, не
   symlink → иначе `E_COMPONENT_TYPE`.
2. **Манифест-байты** — лимит размера → `E_MANIFEST_TOO_LARGE`; UTF-8/BOM
   → `E_UTF8`.
3. **JSON** — дубли → `E_JSON_DUPLICATE_FIELD`; синтаксис →
   `E_JSON_MALFORMED`; float/константы → `E_FIELD_TYPE`.
4. **Схема** — набор/типы полей → `E_FIELD_UNKNOWN`/`E_FIELD_MISSING`/
   `E_FIELD_TYPE`; `schema_version` → `E_SCHEMA_UNSUPPORTED`;
   значения/паттерны/enum/диапазоны → `E_FIELD_VALUE`; набор компонентов
   → `E_COMPONENT_SET`.
5. **Подпись и доверие** — `signing_key_id` в keyring → `E_KEY_UNKNOWN`;
   ключ отозван → `E_KEY_REVOKED`; длина подписи ≠ 64 →
   `E_SIGNATURE_LENGTH`; Ed25519 verify по точным байтам →
   `E_SIGNATURE_INVALID`; `release_counter < keyring.counter_floor` →
   `E_COUNTER_BELOW_FLOOR`.
6. **Компоненты** — размер файла ≠ `size_bytes` → `E_COMPONENT_SIZE`;
   SHA-256 потоком ≠ манифесту → `E_COMPONENT_SHA256`.
7. **Профиль** — `environment_profile` не в квалифицированных для
   установки (`console`) → `E_ENVIRONMENT_UNSUPPORTED`; иначе
   `(rootfs_profile, environment_profile)` ≠ локальный → `E_PROFILE_MISMATCH`.
8. **Состояние** — `state_schema_target` ≠ локальной схеме, или
   `state_schema_min_readable` > локальной, или
   `rollback_compatible_with_previous=false` → `E_STATE_INCOMPATIBLE`.
9. **Counter** — §8 (`E_COUNTER_*`).

## 8. Release counter, pending/accepted и rollback

Локальное состояние (persistent transaction state реализует U0-1B+;
здесь — семантика): `accepted_counter` — наибольший counter когда-либо
подтверждённой (bless) установки, монотонно возрастает, **никогда не
убывает**; `pending` — необязательная запись `{counter, manifest_sha256}`
подготовленного, но не подтверждённого обновления.

Неконсистентное локальное состояние — fail closed: если `pending`
присутствует и `pending.counter ≤ accepted_counter`, любая проверка →
`E_COUNTER_STATE_INCONSISTENT` до прочих counter-решений.

| Ситуация | Решение |
|---|---|
| нет pending, `counter > accepted` | `NewInstall` |
| `counter == accepted` | `E_COUNTER_REPLAY` (эта версия уже установлена) |
| `counter < accepted` | `E_COUNTER_DOWNGRADE` |
| `counter == pending.counter`, SHA манифеста совпал | `ResumePending` — повторная попытка того же pending (включая после прерывания подготовки) |
| `counter == pending.counter`, SHA иной | `E_COUNTER_PENDING_MISMATCH` |
| `counter > pending.counter` (pending есть) | `E_COUNTER_PENDING_CONFLICT` — **не** supersede |
| `accepted < counter < pending.counter` | `E_COUNTER_STALE` |

Разделение операций:

- **Установка нового** — только `NewInstall` (нет pending) или
  `ResumePending` (тот же pending). При наличии pending новый counter
  **не** вытесняет его автоматически: сначала предыдущая транзакция
  должна быть завершена или безопасно отменена владельцем состояния
  (installer/transaction engine поздних этапов), и лишь затем возможна
  новая установка.
- **Повтор pending** — только при байт-идентичном манифесте
  (ResumePending); подмена bundle под тем же counter невозможна.
- **Возврат к previous-good** — не установка bundle: counter-проверки не
  применяются, `accepted_counter` не понижается, уже установленный слот
  не требует манифеста. Запрет replay потому не блокирует разрешённый
  fallback. После подтверждённого fallback на previous-good pending
  снимается (installer/boot-механика U0-2+); повторная установка того же
  bundle после этого — новое явное действие пользователя
  (`counter > accepted`), автоматический retry запрещён политикой.
- `accepted_counter` обновляется только после bless-подтверждения,
  никогда на стадии подготовки. Прерывание до записи pending — повтор
  как `NewInstall`; после записи — как `ResumePending`.

## 9. Защита от подмены между проверкой и использованием (TOCTOU)

Честные границы (исправление U0-1B): открытый fd защищает от подмены
**пути**, но не от изменения **содержимого того же inode**
процессом с правами записи. Полной защиты от TOCTOU на основании fd
не заявляется.

Verifier обязан:

- закрепить дескриптор каталога bundle и открывать компоненты
  относительно него (`openat`), не переоткрывая по полным путям;
  symlink/traversal исключены на уровне имён и `O_NOFOLLOW`;
- открывать каждый файл один раз с `O_NONBLOCK` (FIFO не блокирует
  открытие) и сразу делать `fstat`: нерегулярный тип отвергается до чтения;
- **удерживать открытые дескрипторы** в `VerifiedBundle`, не переоткрывать
  компоненты по путям;
- **сохранять проверенные размеры и SHA-256** каждого компонента;
- **сохранять точные проверенные bytes манифеста** и его digest —
  именно они были подписаны и проверены, а не повторно читаемый файл.

Будущий installer обязан **повторно проверить фактически записываемые
байты** (перехешировать поток записи, сверяя с сохранёнными digest) и
**записанный слот до активации** (offline verity/UKI-согласованность,
§10). Verifier не пишет в bundle и не предоставляет интерфейсов записи
на устройства; каталог bundle рекомендуется держать read-only.

## 10. Что проверка манифеста НЕ доказывает

Валидный bundle по этому документу **не доказывает** фактическую
согласованность компонентов между собой. Отдельные проверки U0-1B/U0-2:

- `usrhash` в `.cmdline` UKI == `usrhash` манифеста;
- `VERSION_ID` в `.osrel` UKI / в `/usr` == `version_id` манифеста;
- производные GPT-UUID пары == половинам `usrhash`;
- `veritysetup verify` пары (data, hash, usrhash) проходит;
- размер EROFS/verity-образов помещается в целевой слот.

## 11. Fixtures

`tests/u0-manifest-v1/` (README с инвентарём): подписанные векторы
`valid-ext4-console`, `valid-btrfs-zstd-ladentra` (настоящая Ed25519
подпись тест-ключом `test-key-1`); схема-негативы подписаны валидно, но
нарушают ровно одно правило схемы; сигнатурные/компонентные негативы —
отдельно. Компоненты — синтетические заглушки, не образы. Регенерация —
`build/u0/1a/make_fixtures.py`, проверка — `build/u0/1a/validate_fixtures.py`
(37/37 PASS в U0-1A; OpenSSL независимо подтвердил P1 и отбил wrong-key).

## 12. API Rust verifier (U0-1B-R, реализован)

```rust
pub struct TrustedKeyring { /* key_id -> {Ed25519 public key, revoked: bool},
                               counter_floor: u64; независимый источник */ }
pub struct LocalProfile { pub rootfs: RootfsProfile, pub environment: EnvironmentProfile }
pub struct PendingRecord { pub counter: u64, pub manifest_sha256: [u8; 32] }
pub struct CounterState { pub accepted: u64, pub pending: Option<PendingRecord> }
pub enum CounterDecision { NewInstall, ResumePending }
pub struct VerifiedComponent { pub name: ComponentName, pub size_bytes: u64,
                               pub sha256: [u8; 32], pub file: std::fs::File }
pub struct VerifiedBundle { pub manifest: ManifestV1,
                            pub manifest_bytes: Vec<u8>,
                            pub manifest_sha256: [u8; 32],
                            pub components: [VerifiedComponent; 3],
                            pub decision: CounterDecision }
pub fn verify_bundle(directory: &Path, trusted_keyring: &TrustedKeyring,
                     local_profile: &LocalProfile, local_state_schema: u64,
                     counter_state: &CounterState)
    -> Result<VerifiedBundle, VerificationError>;
```

`VerifiedBundle` конструируется только функцией выше; публичного
конструктора из непроверенных данных нет. Дескрипторы и метаданные
принадлежат `VerifiedBundle`; интерфейсов записи на устройства нет.

Требования: read-only (без записей), `deny_unknown_fields`, собственный
детект дублирующихся ключей (serde_json по умолчанию «последний
выигрывает» — неприемлемо), ручные range-checks u64, потоковый SHA-256
без загрузки компонентов в RAM, bounded read манифеста (16 KiB),
`O_NOFOLLOW`-открытия §9, `BundleError` с кодами §7 один-в-один.

## 13. Открытые вопросы для U0-1B/архитектора

1. Формат доверенного keyring в установленной системе и точка обновления
   ключей (подписанный rotation-bundle vs локальная политика).
2. Минимальный counter при отзыве ключа: локальная константа vs поле схемы v2.
3. `version_id` как обязательное равенство `VERSION_ID` — жёсткое правило 1B?
4. Лимит манифеста 16 KiB достаточен при росте числа полей — пересмотр только со схемой v2.
5. Нужен ли в v1 необязательный аудит-поля (created) — сейчас отклонены как unknown.
6. Политика `pending` после fallback: хранить failed-pending для диагностики или очищать сразу.

## 14. Реализация U0-1B-R (2026-12-10)

Crate `crates/ladentra-update-verifier` (workspace в корне репозитория,
`Cargo.lock` зафиксирован; сборка/тесты — `cargo test --offline --locked`
после разрешённого fetch). Зависимости: serde 1.0.230, serde_json 1.0.157,
sha2 0.10.9, ed25519-dalek 2.2.0, libc 0.2.191 (+41 пакет всего в lockfile;
полный инвентарь с checksum-префиксами и лицензиями —
`build/u0/1b-r/dependencies.tsv`). Security audit зависимостей не
выполнялся и не заявляется.

Реализовано по настоящему документу с исправлениями U0-1B: строгие
типизированные `Deserialize` (дубли/unknown/missing на всех уровнях,
строгий u64: float→type, overflow/negative→value), bounded read 16 KiB,
UTF-8/BOM, `verify_strict`, независимый `TrustedKeyring` с revoked и
`counter_floor`, потоковый SHA-256, `openat`+`O_NOFOLLOW`+`O_NONBLOCK`+
`fstat` (symlink/FIFO отклоняются без блокировки), fd остаются в
`VerifiedBundle` (поля приватны, публичного конструктора нет), писательских
интерфейсов нет.

Тесты: reference fixtures — все 33 кейса (с поправками ожиданий:
`ladentra` → `E_ENVIRONMENT_UNSUPPORTED`, pending-conflict/stale/
inconsistent); security — RFC 8032 §7.1 TEST 1 known-answer + bundle-подпись этим
ключом, revoked, counter floor, nested duplicate, FIFO, TOCTOU-граница
(изменение содержимого inode после проверки видно только повторным
хешированием — обязанность installer), неизменность bundle при verify.
Итого **11/11 PASS**, 0 warnings. Исторические Python-результаты U0-1A
(37/37) не переписывались и перепроверены без изменений.
