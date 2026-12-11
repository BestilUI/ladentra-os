# Ladentra Updater — архитектура v2 (U0-4-R)

**Статус:** инженерная stand-реализация, доказанная сквозным тестом
U0-4-R (R0/A → R1/B → R2/A → rollback R1/B, fault fallback).
Продуктовый trust provisioning, Secure Boot, сетевой updater, UI и
миграции пользовательского состояния — вне задачи (U0-5/U0-6/U0-7).

## Исходный код

- `crates/ladentra-update-verifier/` — существующий verifier манифеста
  v1 (Ed25519, хеши, counter/pending политика). Без изменений.
- `crates/ladentra-updater/`:
  - `src/main.rs` — CLI;
  - `src/ops.rs` — plan/stage/evict/publish/activate/reconcile/
    rollback/abort/health;
  - `src/gpt.rs` — GPT parse/verify/finalize;
  - `src/system.rs` — runtime-активный слот, discovery физических слотов;
  - `src/state.rs` — durable state v2 + миграция v1;
  - `src/uki.rs` — PE `.osrel`/`.cmdline`;
  - `src/paths.rs` — production/test пути.

## Физические слоты vs релизы

Физическая идентичность слота — устойчивая позиция в GPT:
пара записей `ladentra-usr-<id>` + `ladentra-usr-<id>-verity`
(`<id>` = `a`/`b`), смежных (verity сразу за usr), с сохранёнными
first_lba/размерами на протяжении всех обновлений. Требуется ровно
две такие пары; любая другая разметка — fail-closed неоднозначность.

Идентичность релиза — его usrhash. PARTUUID активной пары выводится
из usrhash запущенного релиза (cmdline ↔ dm-verity root hash ↔ lsblk),
а не из имени A/B: сначала по runtime определяется активный слот,
целевой — второй. При смене релиза в слоте его GPT UUID перезаписываются
производными нового usrhash (типы становятся DPS, если были staging),
позиция/имя/границы сохраняются. GPT пишется backup→primary с CRC и
fsync, rescan выполняется `partx -u` (BLKRRPART на живом root даёт
EBUSY — доказано диагностикой U0-4), затем ожидается появление
by-partuuid линков. Запись в активный слот запрещена проверкой до
деструктивных операций в plan и повторно в stage.

## Порядок безопасного вытеснения (stage)

1. Проверить bundle, фактический runtime-слот, GPT и совместимость
   (`verify`/`plan`, без мутаций; eviction-план ownership валидируется
   уже на plan — неоднозначная принадлежность UKI = отказ до pending).
2. Durable pending (`verified`) с target-слотом, снимком running
   prev-good и записью вытесняемого релиза.
3. Подтвердить, что текущий running UKI присутствует на ESP; loader
   default выставится на него при activate и уже стоит как fallback.
4. Decommission вытесняемого UKI: файлы на ESP, чьих cmdline usrhash
   равен вытесняемому (или чьё имя принадлежит вытесняемому релизу),
   после ownership-проверки удаляются; если Preferred/OneShot указывали
   на них — Preferred сначала переводится на запущенный entry, OneShot
   снимается. Чужие/неизвестные UKI не трогаются; неоднозначность —
  fail-closed. Фаза `evicted` персистится; с этого момента вытесняемый
   релиз больше не rollback-доступен.
5. GPT-финализация целевого слота под новый usrhash (если нужно).
6. Инвалидация (первые 4 KiB каждой партиции), потоковая запись обоих
   компонентов с tee-хешем, fsync, durable readback, `veritysetup verify`.
7. Публикация counted UKI (temp→fsync→rename→dir fsync→readback).
8. Activate: loader.conf default = prev-good (запущенный на момент
   begin), Preferred = кандидат, readback efivar; фаза персистится
   до reboot. Default на неподтверждённый кандидат никогда не ставится.

Прерывание после шага 4 не оставляет Preferred/OneShot/default
указывающими на уничтожаемый образ: default — запущенный релиз,
Preferred защищён шагом 4. FAT rename-атомарность не заявляется;
публикация считается завершённой только после readback-хеша.

## Модель состояния (schema v2)

`state.json` (atomic replace + fsync):

- `accepted_counter` — anti-replay floor, монотонный, никогда не
  понижается (в т.ч. при rollback);
- `floor_record` — исторический рекорд релиза, поднявшего floor
  (может указывать на уже вытесненный релиз — это не rollback-цель);
- `slots[]` — реестр физических слотов и релиза, физически
  содержащегося в каждом (usrhash сверяется с текущими GPT UUID);
- `prev_good` — второй слотный релиз, доступный для явного rollback
  (после rollback prev_good и запущенный релиз меняются ролями —
  повторный rollback является явным переключением на другой
  установленный релиз, install при этом по-прежнему гейтится floor);
- `pending` — транзакция с фазой, digest, target-слотом,
  prev-good снимком и вытесняемым релизом;
- `history` — ограниченная история исходов.

Миграция v1→v2 при загрузке: counter/pending/history сохраняются,
слоты восстанавливаются из фактического GPT и runtime; при
неоднозначной GPT — fail-closed без записи. Автоматического сброса
состояния, counter или keyring нет. Keyring — политика в
`/etc/ladentra/updater/keyring/`, состояние — `/var/lib/...`.

`status` показывает раздельно: floor, фактически запущенный релиз
(версия/usrhash/EntryId), запущенный физический слот, содержимое
слотов и реальную доступность rollback (другой слот содержит релиз
и его UKI присутствует на ESP).

## Подтверждение bless (acceptance proof)

Accepted продвигается в reconcile только при полном наборе:

- есть pending в фазе activated/booted;
- runtime usrhash и dm-verity root hash равны candidate usrhash;
- активный физический слот равен target-слоту pending, его PARTUUID
  равны производным candidate usrhash;
- запущенный `/usr` VERSION_ID равен manifest version_id;
- uncounted UKI с именем candidate entry существует, его SHA-256
  равен подписанному компоненту, `.osrel` VERSION_ID и cmdline
  usrhash совпадают;
- LoaderEntrySelected равен candidate entry;
- counted-файл отсутствует (bless переименовал его) И
  (`systemctl show systemd-bless-boot` Result=success в этой загрузке
  ИЛИ LoaderBootCountPath отсутствует — кейс следующей ordinary
  загрузки после сбоя между bless и accepted);
- существует durable assessment (`assessment.json`), записанный юнитом
  `ladentra-update-assess.service` после всех обязательных health
  проверок в counted-загрузке и привязанный к transaction_id, manifest
  digest, release counter, физическому слоту, usrhash, VERSION_ID,
  UKI digest+entry и фактическому boot ID этой загрузки. В той же
  загрузке boot_id assessment обязан равняться текущему; на следующей
  ordinary загрузке (окно между bless и accepted) допускается
  assessment предыдущей counted-загрузки при полном совпадении
  остальных полей. Отсутствующий, чужой, stale или неуспешный
  assessment acceptance не даёт.

Ручное удаление counted само по себе acceptance не даёт: без
совпадения SHA uncounted UKI и прочих признаков proof отклоняется и
counter не двигается (outcome `candidate-booted-not-accepted`).
LoaderBootCountPath при этом законно присутствует всю загрузку
после bless и в доказательство не входит.

## Фазы и resume/reconcile

Фазы: `verified → evicting → evicted → gpt-finalized → staging →
staged → publishing → published → activated → booted`.

- `verified/evicting`: eviction идемпотентна (повторный скан).
- `evicted/gpt-finalized/staging`: stage переписывает пару полностью.
- `staged`: stage проверяет readback и пропускает запись при совпадении.
- `publishing`: resume чистит temp, counted с верным хешем принимается.
- `published`: только activate.
- `activated/booted`: только reconcile/rollback-контур; install/stage
  отклоняются pending-конфликтом verifier’а.
- Boot reconcile при неактивированном pending — `pending-resumable`
  без мутаций; явная отмена — только `abort` (снимает counted,
  возвращает Preferred, чистит pending → history `aborted`).
  Abort активированной транзакции запрещён.
- Exhausted candidate на prev-good — `failed` (counted удалён,
  Preferred возвращён); при оставшихся tries reconcile не трогает
  ни tries, ни Preferred.
- Rollback персистится одной атомарной записью до reboot; boot после
  rollback видит отсутствие pending и корректный runtime.

## Health-интеграция

Stock health/bless не изменяются. Поверх — постоянный механизм:
`ladentra-update-health.service` (RequiredBy=boot-complete.target,
перед stock health) проверяет VERSION_ID counted UKI против
запущенного `/usr`; OnFailure обоих health-юнитов вызывает
`health-failure-reboot`, который перезагружает только если запущен
именно pending counted-кандидат. На здоровом previous-good политика
— no-op.

## Границы и NOT RUN

- Третьей физической пары нет и не создаётся: последовательные
  обновления переиспользуют две пары; новый distinct usrhash пишется
  в неактивную пару с вытеснением прежнего релиза.
- GPT — 512b секторы (детект есть, 4K-native не квалифицирован).
- Бинарь стенда ставится bootstrap’ом в writable root; продуктово
  должен собираться в `/usr` рецептом образа.
- Полная crash/ENOSPC/watchdog матрица — U0-6. В U0-4-R доказаны:
  прерывание записи в staging с resume, публикация/активация после
  resume, bless-window accepted, rollback, anti-replay,
  fault-exhaustion fallback.

## Квалификация U0-6 (2026-12-11, исполнитель PARTIAL — см. build/u0/6)

Новый формат managed-состояния: numeric `schema=2` + `format_rev=3`
(+ per-record `priority`). **Preflight-инвариант** (`build_plan`, до
pending/GPT/ESP/EFI/managed мутаций): target ≤3 (rollback-compatible
by construction), нет миграционного журнала, numeric schema ≤2,
`format_rev` — целое число, effective format в
[min_readable..target]. Подписанный `rollback_compatible_with_previous`
сам по себе доказательством не считается. **Assess** так же отклоняет
numeric schema>2 с format_rev и без него (absence of extension field
не обходит проверку), нецелый format_rev и отсутствие журнала не
допускается одновременно с bless.

**Writer-gate при неразрешённом журнале.** Поддерживаемые entrypoints —
текущие journal-aware инструменты (`/opt/ladentra/state-tool-v{1,2,3}`
в stand, `/usr/lib/ladentra/state-tool` в образе): v1 отказывает под
flock при наличии журнала (re-check внутри lock), v2/v3 завершают или
откатывают журнал под тем же lock до записи. Оригинальные бинари U0-5
(a740c5e9…/4ff4e456…) сохраняются как forensic/rollback-доказательство
(0700, `GATE.txt`): **оригинальный v2** при prepared journal 2→3
fail-closed (rc2, файл неизменен), при post-image завершает commit;
**оригинальный v1 журнал не проверяет** и при прямом вызове во время
unresolved journal пишет divergent состояние (recovery затем rc2
fail-closed, файл цел, нужен ручной путь оператора). Поэтому оригинал
v1 допустим только после разрешения журнала (например, после rollback,
когда журнал чист) — это и доказано сквозным тестом. Защита от
произвольного локального root/ручного bypass не обещается.
Boot-gate: migrate RequiredBy boot-complete перед assess; assess не
даёт bless при журнале. Продуктовый вывод для U0-7: все product writers
обязаны быть journal-aware (общий library gate); прямой вызов
сохранённого оригинала не является product entrypoint.

**Crash/ENOSPC.** Фазы verified→…→booted host-матрицей зелёны
(resume/reconcile без мутаций активного слота/GPT/ESP/floor).
QEMU: abrupt QMP quit посреди staging (ext4, zstd) → restart
pending=staging → resume/abort чисто; root ENOSPC при записи state
(rc2, pending=none), ESP ENOSPC — precheck до мутаций, resume после
освобождения до accepted; Btrfs data ENOSPC — rc2, файл неизменен,
после освобождения запись успешна. **Btrfs metadata ENOSPC НЕ
воспроизведён** (bounded probe 2000 пустых файлов; гостевого btrfs
userspace нет) — claim по metadata-safe ограничен. Torn primary GPT
(entries CRC): previous-good грузится, boot chain восстанавливает
primary из backup до первого userspace (точный компонент не
изолирован); updater сам GPT молча не чинит (host fail-closed).
ESP FAT после abrupt получает dirty bit (fsck.fat rc1 только по
dirty/backup diff).

**Verity.** Повреждение байта candidate usr после stage: dm-verity
«data block 1 is corrupted» в initrd, кандидат не принимается,
3 попытки исчерпаны (внешние QMP reset в этом сценарии), fallback
previous-good, floor не сброшен.

**Watchdog.** QEMU i6300esb + гостевой i6300esb драйвер +
`RuntimeWatchdogSec=30s` (только тестовый профиль): hang после
арминга (~19 c после switch-root) → 3/3 автономных device reset
(«panic → reset ~30 c», без guest reboot line), tries исчерпаны,
fallback previous-good, здоровая загрузка 90 c без ложных reset.
Hang **до** арминга (и pre-userspace) автономно не доказан (гонка
арминга; 2/3 без reset за 210 c) — внешний reset → loader fallback
показан отдельно. Эмулированный watchdog не является гарантией для
реального железа/прошивок; ранний hang остаётся открытым gate.

**Профили (ADR-011), QEMU/UEFI.** ext4, btrfs (plain) и
btrfs-zstd:3: фактические fstype/mount options подтверждены
`findmnt` (zstd — `compress=zstd:3` из rootflags UKI, кандидат и
previous-good когерентны), подписанный update 0.7.0/110, native
migration/assessment/bless, cross-boot accept, rollback с сохранением
профиля и original-reader compatibility, offline `btrfs check
--readonly`/`e2fsck -n`/ESP fsck чисты (кроме dirty-bit пометки
выше). Baseline Btrfs: конверсия root host-side (qemu-io write,
sha256 партиции байт-в-байт), fault-сессии на disposable overlays.
Ресурсный gate стадии (пик ≤2 GiB) нарушен на одном шаге сборки
raw-baseline (~3.27 GB, раскрыто в build/u0/6/allocation-timeline.tsv)
— потому статус исполнителя PARTIAL, не DONE. Продуктовые границы
без изменений: продуктовая доставка updater/units — U0-7; Secure Boot,
network updater, installer, hardware qualification не квалифицированы.

## Дополнение U0-6-R (2026-12-11)

**Runtime gate вместо декларации:** в shared writable root bootstrap
ставит `ladentra-state-gate.service` (RequiredBy boot-complete,
After=ladentra-state-migrate) со скриптом
`/opt/ladentra/state-gate.sh`: при наличии журнала запускает
`state-tool-v3 recover-rollback` до того, как boot-complete/mutli-user
разрешат writers. На previous-good после упавшего кандидата журнал
разрешён автоматически до login (pre-image сохранён побитово, gate
Result=success, failed units 0). Preflight дополнительно требует gate
unit+requires-link в running release — без gate journalled-переход
отклоняется до pending/GPT/ESP/EFI/state мутаций (двухшаговая
доставка: сначала gate, потом форматные миграции). Поддерживаемые
writers — current journal-aware entrypoints; оригиналы v1/v2 остаются
forensic (0700): v1 при unresolved journal небезопасен при прямом
вызове (доказано в U0-6), после recovery/rollback оба пишут точно.

**Crash-срезы (env-failpoints только в тестах):** GPT after-backup →
дивергентные валидные копии: строгий парсер отклоняет, статус
деградирует, mutating-операции fail-closed; новый `gpt-reconcile`
восстанавливает primary **только** если backup == patch(primary,
durable pending target) — без blind trust свежей копии. Publish
before-rename → resume чистит temp и публикует. Activate после
Preferred, до durable activated: counted UKI после abrupt quit
оказался 0-байтным (механизм UNKNOWN, тот же паттерн потери данных,
что однажды у bootstrap-бинаря), кандидат не грузился, acceptance не
произошло (assess skip по фазе), abort → чистое состояние, затем
штатный accept+rollback. Publish-after-rename гостевым срезом не
прогонялся (host-семантика U0-6).

**Watchdog:** initrd тестового кандидата (модуль i6300esb в initrd +
`RuntimeWatchdogSec=30s` drop-in в initrd) армируется при появлении
устройства (~+3 с после insmod); hang в initrd (panic) → автономные
device reset 3/3, fallback. Stall assess-юнита (60 с TimeoutStartSec)
независимо от кормления PID1 завершается health-reboot циклами 3/3 —
deadline здоровья не заменяет watchdog и наоборот. До армирования и
до PID1 автономность не доказана: documented manual path — внешний
reset, loader сам выбирает previous-good после исчерпания tries.
Эмулированный i6300esb — не hardware-гарантия.

**Btrfs metadata/ESP:** metadata ENOSPC воспроизведён на plain
(447552 пустых файла; Metadata DUP 94%, data свободна 192 МиБ; state и
install fail-closed, после освобождения — recovery; offline check
чист). ESP dirty bit: гостевые rw mount-циклы и stop automount его не
снимают (fsck.fat в образе отсутствует); безопасный recovery —
verify (`fsck.fat -n`: только dirty diff) → `fsck.fat -a` на копии
образа → writeback → rc0, только на disposable носителе. Продуктовому
образу нужен dosfstools или иное решение по automount-семантике
(вход для U0-7).

## Дополнение U0-6-R2 (2026-12-11): durability и activation intent

**Публикация:** порядок temp fsync → rename → dir flush → readback →
durable phase. `fsync_dir` усилен `syncfs(2)` (ошибка flush, кроме
EINVAL-unsupported, фатальна: durable-фаза при ошибке не сообщается) —
dir-fsync на FAT не гарантировал сброса суперблока целиком, что
соответствовало наблюдавшейся после abrupt quit потере содержимого
counted UKI при сохранённой записи каталога (механизм микропотери в
R остался UNKNOWN и как риск задокументирован). Срез после rename:
host-extract в момент quit даёт size/sha по манифесту, cold-проверка
после reboot совпадает, фаза остаётся publishing до commit. QEMU:
стандартный writeback без unsafe-режимов; host-extract — ground truth
персистентности, guest pagecache readback таковым не является.

**Активация:** durable intent — фаза `activating` пишется **до**
loader-default/Preferred мутаций. Assess принимает activating;
reconcile промоутит activating→activated только когда запущен именно
кандидат и counted потреблён bless'ом, acceptance — полным proof
(assessment обязателен); abort отказывает, пока запущен кандидат.
Гостевой срез после Preferred: кандидат реально грузится (tries
+3-0→+2-1 без rearm), assessment привязан к boot_id, promotion→accept
один раз, повторный reconcile идемпотентен, abort-refused; затем
штатный accept/rollback. Незавершённая активация без assessment
никогда не двигает floor (host-негатив).

**Gate-порядок:** якорь `Before=boot-complete.target` оказался
ненадёжен (на обычных загрузках boot-complete не активируется —
gate не запускался вовсе, Result=success по умолчанию); gate
перенесён на `Before=basic.target` (+basic.target.wants), preflight
валидирует содержимое юнита, canonical requires-link и
исполняемость скрипта, а не только наличие файлов. Divergent журнал:
gate fail-closed на загрузке, журнал и данные сохранены, поддержанный
writer отказывает; восстановление pre-image → gate success.

Интеграционные требования для U0-7 (hand-off, не реализация):
двухшаговая доставка (gate/updater в running release — до
journalled-миграций), подписанные бандлы и ключи только из доверенного
канала, immutable /usr упаковка, failpoint-код исключён из shipped
сборок (env-хуки только тестовые), dosfstools/rescue для ESP,
совместимость и recovery-пути — по матрицам R/R2.

## Дополнение U0-7A (2026-12-11): подготовка первого обновления VM0

Подготовка (не выполнение) первого пользовательского обновления на
disposable VirtualBox-эквиваленте O-F lineage: двухшаговый путь
«bootstrap (updater/gate/keyring + обязательная инициализация appstate
schema2 при отсутствии состояния на legacy lineage) → отдельная
layout-миграция append пары B в хвост GPT → install/activate
подписанного выпуска (counter 110, отдельный release-ключ u07a-release-1,
приватный только на хосте) → counted boot → ordinary-boot принятие
boot-службой → rollback». Найден и закрыт boot-time wedge reconcile
на VirtualBox (`active mapping ambiguous` до устоявшихся dm/lsblk
отображений): retry окна ~90 с только для транзиентной ambiguous-ошибки
(прочие ошибки немедленны, sync_slots без persist побочных эффектов
не имеет) + ordering юнита после systemd-udevd; host-тест retry добавлен.
Failpoint-хуки исключены из release-сборок через `debug_assertions`.
В готевом образе отсутствуют `diff`/`fsck.fat` — для пользовательской
процедуры не требуются (сравнение GPT по печати sfdisk), dosfstools
остаётся входом для продуктового образа. Полный файловый backup/restore
boot на disposable не исполнялся (доказан snapshot restore); процедура
для пользователя — `build/u0/7a/INSTRUCTION-B.md`, U0-7B — HOLD до
ревью и явного согласия пользователя.
