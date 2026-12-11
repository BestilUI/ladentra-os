# HOME-SETUP — перенос Ladentra на домашний ПК (LAD-HANDOFF-001)

Контрольная точка: ветка `handoff/u0-7a-20261211` (после commit пользователем —
SHA вписать в TRANSFER-MANIFEST). Ветка `main` не изменяется. Принятый выпуск
0.7.0/counter110 не пересобирается: на домашнем ПК используется готовый
подписанный `delivery-u07a.vdi` из transfer-комплекта. Приватный ключ подписи
в комплект не входит и для установки уже подписанного выпуска не нужен.

Пути домашнего ПК не предполагаются совпадающими с рабочим. Ниже `<REPO>` —
корень клона, `<VMFOLDER>` — фактический каталог VM, `<VBOX>` — фактический путь
к VBoxManage.exe на вашей машине.

## 1. Клонирование и checkout контрольной точки

```powershell
git clone https://github.com/BestilUI/ladentra-os.git
cd ladentra-os
git fetch origin
git checkout handoff/u0-7a-20261211
git status --short
```

Ожидание: рабочая копия чистая или только ваши локальные изменения; HEAD ==
SHA контрольной точки (сверьте с TRANSFER-MANIFEST).

## 2. Восстановление среды WSL (фактическая среда — Arch Linux, как на рабочем ПК)

Дома предполагаем тот же используемый дистрибутив: Arch WSL. Ubuntu не используется.

```powershell
wsl --list --verbose
# если дистрибутива Arch нет:
wsl --install -d archlinux
```

Внутри Arch WSL (пакеты — pacman):

```bash
sudo pacman -Syu
sudo pacman -S --needed git curl qemu-system-x86 qemu-img ovmf mtools dosfstools python python-cryptography rustup
rustup default stable
. "$HOME/.cargo/env"
cd "$HOME/ladentra-os"   # фактический <REPO> в WSL
cargo test --offline -p ladentra-updater -p ladentra-state-tool -p ladentra-update-verifier
```

- Первый `cargo build` без сети может потребовать одноразовой загрузки
  зависимостей из Cargo.lock (каталог `target/` не переносится).
- Для U0-7B (только обновление VM) WSL и Rust не нужны.
- Для дальнейшей разработки нужны также: mkosi и образ O-F
  (`build/l0/o-f/ladentra-l0-o-f.raw` в git не входит; пересобирается
  существующими рецептами репозитория) и скрипты в `tools/u0/7a/`
  (воспроизводят disposable-стенды; рабочий каталог сборки остаётся
  `<REPO>/build/u0/7a/`, он в .gitignore).

## 3. Перенос и регистрация Ladentra-VM0 (приватный канал, не Git)

VM передаётся только после вашего отдельного согласия на копирование и выбора
приватного канала — в git и публичный интернет VM не входит.

1. Установить VirtualBox 7.x на Windows-хост.
2. Поместить папку VM целиком (файлы `.vdi`, `.vbox`, `.nvram` с именами из раздела VM в TRANSFER-MANIFEST) в `<VMFOLDER>` — например
   `<диск>:\\VirtualBox VMs\\Ladentra-VM0\\` (фактическое имя папки — из комплекта VM).
3. Проверить контрольные суммы по TRANSFER-MANIFEST (раздел VM):

```powershell
Get-FileHash "<VMFOLDER>\<имя>.vdi","<VMFOLDER>\<имя>.nvram" -Algorithm SHA256
```

4. Зарегистрировать, если VirtualBox не видит VM:

```powershell
& "<VBOX>" registervm "<VMFOLDER>\<имя>.vbox"
& "<VBOX>" showvminfo "Ladentra-VM0" --machinereadable | Select-String "VMState=|SATA-0-0"
```

5. Проверить хеш `delivery-u07a.vdi` из transfer-комплекта
   (`26ce81c725b33f62ce4f0a5fd741a463a0804ce3a9d4ca6dba66b23acb1e583f`).

EFI NVRAM сохраняется как файл `.nvram` рядом с `.vbox` в `<VMFOLDER>`;
перенос только `.vdi` без `.nvram` — неполный и запрещён.

## 4. Первая обычная загрузка перенесённой системы

VM выключена (poweroff) → запустить → войти своим паролем локально →
`systemctl --failed` пуст, ваши файлы на месте → `systemctl poweroff`.
Это проверка переноса, не обновление. До создания резервной копии (шаг 5)
никаких обновлений не выполнять.

## 5. Независимая резервная копия перед будущим обновлением

По INSTRUCTION-B.md (U0-7B) шаг 2: при выключенной VM скопировать всю папку
VM в новое место, сверить SHA-256 всех файлов (`Get-FileHash`). Snapshot —
не backup. Свободно на диске: ≥1 GiB, рекомендуется ≥2 GiB.

## Что нужно непосредственно для U0-7B

- Transfer-комплект: `delivery-u07a.vdi`, INSTRUCTION-B.md (актуальная версия).
- VirtualBox на хосте, выключенная перенесённая VM0 + её резервная копия (шаг 5).
- ≥2 GiB свободного места на диске backup; в госте ≥700 MB на `/`.
- Ваш локальный пароль VM (никуда не передавать).
- WSL/Rust/исходники для самого B не требуются.

## Что потребуется только для дальнейшей разработки

- WSL + Rust + QEMU/OVMF/mtools/dosfstools/python3-cryptography (шаг 2).
- Рецепты и скрипты репозитория: `crates/`, `tools/u0/7a/`, `tools/u0/6/`,
  тесты `tests/u0-manifest-v1/`, `tests/smoke/vm0_credential.py`.
- Образ O-F для disposable-стендов (пересобирается, в transfer не входит).
- Подпись новых выпусков: приватный ключ остался на рабочем ПК (только хост);
  без него на домашнем ПК можно выпускать только новые релизы с новым ключом,
  принятый 0.7.0 остаётся тем самым подписанным артефактом из комплекта.
