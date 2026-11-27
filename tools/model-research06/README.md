# SPLime research06 · data-only local tooling 0.1.3

Отдельный research wheel; не входит в SDK/Console. Только явно указанные local regular files, без поиска моделей, imports/exec/dlopen исследуемых bytes. Production egress disabled, бюджет0, runtime/inference NOT_RUN. `OBSERVED` — синтаксис и наблюдаемые bytes в указанном scope, не пригодность профиля/движка. Все fixtures синтетические.

CLI установленного wheel:

```sh
splime-research06 preflight --root /absolute/owned/output --needed-disk 320000000
splime-research06 archive --input /absolute/own/fixture.tar.gz --identity /absolute/own/archive-identity.json --root /absolute/owned/empty-output --entry bin/llama-cli
splime-research06 gguf --input /absolute/own/fixture-prefix --identity /absolute/own/prefix-identity.json --root /absolute/owned/output
splime-research06 validate-result /absolute/owned/output/job-ID/result.json
```

Нет fetch/enable-production команды или env switch. Выход0 только OBSERVED / успешный validator/preflight;2 для BLOCKED/FAILED. До inspect CLI проверяет настоящий native available/RSS/disk (4GiB OS reserve,1GiB disk reserve). Это advisory preflight, не Host reservation/hard sandbox. API `inspect.run` используется bounded own fixture harness; вызывающий отвечает за preflight. Один flock writer на research root, archive первым в пустом root, затем до пяти GGUF results. Второй expanded tree/оставшийся failed root не создаётся молча: нужен отдельный явный cleanup/adjudication. Создание другого root не даёт сетевых полномочий или общего host admission.

Identity закрытая: `kind` synthetic/future-real; `url`, immutable `revision`, `full_bytes`, trusted `full_sha256`; response `{requested_range,status,etag,content_range}`. Для prefix —206 и exact range; полный SHA из provenance не сравнивается с prefix digest. Fixture URL `synthetic://own-fixture/research06` не сетевой источник. Future-real — только метка provenance для будущего отдельно разрешённого local input, не право что-либо получить.

`result-v1.schema.json` — packaged closed JSON Schema2020-12; `inspect.validate_result` дополнительно проверяет semantic constraints/limits. format `splime-research06/1`, parser0.1.3, recipe1. CLI preflight/validation/command diagnostic имеют отдельные versioned форматы `splime-research06-preflight/1`, `splime-research06-validation/1`, `splime-research06-diagnostic/1`; они не являются inspection results. Unknown versions/layouts/types fail closed. FAILED job очищает только доказанные owned inode objects, не публикует частичный manifest; cleanup ambiguity сохраняет blocker/счётчики partial bytes. `result.json` публикуется через fsynced temporary+atomic no-overwrite link. Полностью записанные BLOCKED observation reports допустимы; они не являются verified bundle.

Счётчики `input_consumed_bytes` — payload bytes, прочитанные local parser (включая ненулевой bounded EOF probe при изменении source); repeated member-header reads — отдельная аналитическая работа, не network. `output_written_bytes` — фактические member writes. `retained_logical_bytes/retained_allocated_bytes` — owned members до manifest; `retained_manifest_bytes` — отдельная точная длина manifest. Post-publication st_blocks измеряется delivery audit. Filesystem directories/metadata не отождествляются с logical file lengths. Retained counters после положительного cleanup0; consumed/emitted/written сохраняют фактический расход. Unknown cleanup сохраняет measured partial counters и blocker.

Подмножества:

- Single gzip, CRC/trailer, USTAR files/directories, portable names depth8/path240/component100,512members, expanded/member256MiB, chunk64KiB. Gzip/tar header/padding/EOF overhead≤1MiB отдельно; tail проверяется по512bytes с precheck. Точный исчерпанный overhead limit может fail closed до trailer. PAX/GNU/sparse/links/special/ambiguous paths/duplicate/case-colliding parents/truncated/trailing/concatenated отвергаются. Физическая раскладка flat `member-NNNN` mode0600, logical paths только в manifest. Это не production runtime tree.
- Mach-O thin64 little-endian arm64 ALL, executable/dylib, bounded load commands≤512/1MiB/member, aggregate retained binary metadata≤1MiB, graph≤4096edges. Поддержаны dylib/rpath/dylinker/build/main/segment64 с section/file spans, UUID/source/linkedit data. Другие commands/FAT/32/endian/arch — typed unsupported. Наличие header/entry/platform не доказывает пригодность binary. Closure следует только exact packaged paths, cycles bounded. System `/usr/lib/`, `/System/Library/Frameworks/` — явно assumed policy, не прочитанные/verified files. Inherited rpath stack, dynamic loads, resources/loader/signature applicability неизвестны. Не сканируется host filesystem.
- GGUF v3 LE prefix≤4MiB; metadata≤512, tensors≤16384, array≤262144, string≤262144, key≤256, dimensions≤4. Typed scalar validation/nonfinite/UTF-8/duplicate/count/overflow/alignment; nested arrays unsupported. Tensor layouts F32/F16/Q8_0/Q4_K/Q5_K/Q6_K по pinned ggml structs, row block alignment, spans against declared full size, no extra tensor reads/decoding. Unknown layouts blocked. Header beyond prefix INCOMPLETE_PREFIX без расширения. qwen2/llama architecture supported, exact context/tokenizer/template/settings только из metadata этого файла. Embedded value digest покрывает exact GGUF value encoding, включая length/type/count для arrays; не отдельный upstream hash.

Bounds проверяются перед недоверенными allocations/writes; каждая parsing loop имеет deadline/cancel checkpoint (30s), bounded structures и incremental chunks. Дополнительный128MiB budget — алгоритмические ограничения и RSS-delta guard каждые128checks, **не системное hard enforcement**. Peak RSS измеряется отдельно. Same-UID attacker, владеющий доверенным private root, вне OS sandbox guarantees; dirfds/NOFOLLOW/inode checks не превращаются в sandbox.

Transport API `transport.Session` — только trusted own test fixture capability из уже bound own loopback socket+nonce+closed paths. Ни hostname, ни внешний/private production URL туда не передаются. Fixture flag не входит в product API. Durable bounded SQLite+flock,6resources, ≤3lifetime attempts/resource, ≤3redirects/attempt, header cap16384, socket2s/deadline30s, chunks≤64KiB. До чтения — durable header credit и один body credit(size+EOF probe) на ответ; crash credit не возвращается. Redirect/error body не читается. Replay проверяет retained object hash ограниченным size+EOF чтением, deadline/cancel и повторным stat, без GET. Fixture capability frozen; literal loopback, исходный bound listener и сохранённая identity повторно проверяются до socket. Retry удаляет только exact owned partial inode прежде новой копии; untracked/stale object блокирует весь root. SQLite≤1MiB+bounded journal≤1MiB, actual input logical cap, st_blocks observation,1GiB free reserve. EOF extra byte, wrong206/range/ETag/size/hash/encoding, duplicate/oversize headers/body отклоняются. Chunked/missing Content-Length unsupported, bounded close. Отсутствие поддержки — blocker для будущего source, без автоматического обхода.

HTTPS/public-DNS/connected-peer/SNI/TLS/allowlist/credential/downgrade policy — проверяемые controlled boundaries `https_boundary` и `controlled_https_connect` с injected DNS/IP/TLS handles, до/после peer checks и закрытием при отказе. Настоящий production HTTPS adapter не включён; actual external HTTPS payload test NOT_RUN. Fixture network — реальный socket loopback, не внешний TLS. Requests не используют proxies/auth/cookies. Debit — conservative **application response reads**, не wire cap (kernel buffers/TLS/TCP/DNS вне измерения); request headers отдельно≤1024/connection, в revised plan явно учтены дополнительно.

Будущая production materialization отсутствует: raw/GGUF downloader не извлекает archive. Нужны отдельный versioned representation, HostIO integration, exact derived member pins/recipe/closure, complete bundle publication/cache/reference cleanup/LKG и acceptance. Каталог остаётся5information_only/0complete profiles. Данные fixture не заполняют MH-04. Полный runbook, primary text ledger и DRAFT future plan: artifacts/personal-local/06/20261103-research20. Следующее решение — независимая проверка tooling; реальный research и07 не начинаются автоматически.

GGUF input_consumed учитывает весь переданный prefix, включая попавшие в него raw tensor bytes. `prefix_bytes_at_or_after_data_base` явно считает этот диапазон, `additional_tensor_read_bytes=0` означает отсутствие дополнительных чтений tensor data за переданным prefix; это не нулевой network расход и не проверка tensor content.

## Repair21 · контракт v1, parser/package 0.1.1

Review21 потребовал R21-01–03; прежний candidate05 и его RED не изменяются. В Repair21 outputs содержали parser_version=0.1.1, format/recipe v1/1. Тогда validator принимал согласованные документы parser0.1.0 и0.1.1; это уточнение внутренних инвариантов v1, не миграция sealed reports и не аттестация их автора. Ранее ошибочно принятые противоречия отвергаются в обеих версиях. Отдельные CLI diagnostic/preflight format v1 сохраняются, их parser_version в Repair21 был0.1.1 (текущая версия ниже).

| Форма | failures | observations/hash | publication | blockers |
|---|---|---|---|---|
| OBSERVED | пусто | полный kind-specific report + hash | job + exact manifest length | пусто |
| BLOCKED observation | пусто | полный report + hash | job + exact manifest length | обязательны, соответствуют GGUF facts/static graph/невыбранному entry |
| BLOCKED parser/ownership refusal | первый failure blocked=true | observations пусты; hash допустим только если полностью согласован с input/read scope | null, manifest0 | исходные blockers/cleanup uncertainty возможны |
| FAILED | первый failure blocked=false | та же отрицательная форма | null, manifest0 | cleanup uncertainty возможна |

Обязательные metrics: input/output consumed/written, previous_jobs logical/allocated, parser_steps, retained_manifest. Успех требует retained logical/allocated pair, без partial counters. Failure после положительного cleanup имеет retained0; cleanup-unknown может иметь измеренные owned counters или отсутствующую пару, но обязательный OWNED_CLEANUP_REQUIRES_REVIEW:job-ID. Partial logical/allocated — пара, возможен temporary manifest сверх member writes в пределах manifest cap. Published manifest cap — declared bounds.manifest; непубликуемый диагностический result ограничен глобальным1MiB, иначе narrowed manifest=1 не позволял бы сообщить отказ. Неизвестные metrics запрещены; emitted bytes только archive. st_blocks/previous output allocation — наблюдения, не вычисляются из logical size и не доказываются произвольным JSON.

Валидатор проверяет доступные из документа связи: exact range/status/content-range/full size/trusted full SHA; nonzero prefix/read length; archive full hash/pin/consumption; metadata key/value ranges/types/array/string limits, header/tensor counts/alignment/spans и context/tokenizer blockers; member paths/objects/digests/counts/expanded/emitted overhead; graph воспроизводится только из документированных dependencies. Он не восстанавливает отсутствующие в report load commands, tensor dimensions или encoded bytes по SHA и не доказывает сами bytes. Prefix SHA никогда не сравнивается с full SHA. Нет payload reads/egress/exec.

Input FD защищён сразу после O_EXCL open. Сохраняется точный текущий dev/inode, rollback разрешает незакоммиченный transaction перед чтением durable row; lost commit ACK не возвращает debit. Текущий созданный inode компенсируется только после закрытия FD/socket. Завершившийся committed complete сохраняется для следующего explicit bounded hash replay. Исторические unbound/stale objects не получают нового in-memory proof. Persistent stat/storage/foreign/physical-end uncertainty retain/block; исходная exception сохраняет type/code и notes с cleanup outcome/причиной. Close при активном fetch отказывает SESSION_BUSY; неизвестный input close удерживает ownership, не выдаёт разрешение другому writer. Это fixture-only lifecycle, не Host authority.

LC_SEGMENT_64: regular section file+VM spans принадлежат parent segment, проверяются file bounds/alignment/mapping; поддерживаются regular и zerofill типы1/12/18. Zero-fill не требует file bytes. Необычные segment flags/section modes и ненулевые relocations unsupported. Для relocation сначала проверяется file span count×8 (relocation_info = int32+uint32 bit fields), затем typed BLOCKED без чтения relocation contents. Ни loader, ни подпись, ни dynamic loads/resources этим не квалифицируются. Primary evidence: pinned Review20 loader.h и сохранённый локальный Apple SDK26.5 mach-o/reloc.h в новом repair run.

После scoped независимой приёмки ремонта нужен отдельный local research runner existing HostIO→transport→owned input→parser→result/positive end, actual own loopback TLS/DNS/IP/SNI/peer fixtures и честный disk accounting contract. Сейчас этот seam не реализуется. Затем — отдельное решение о bounded real data research, production materialization и3–5exact profiles, independent accepted06. Только затем07+MH→base08→independent08→HR-A→gate→HR-B→gate→09(base+MH+CO+HR)→10–18; CO-X1 отдельно после09, OpenClaw19–27 после accepted18. Budget0, no runtime/inference.

## Repair22 · parser/package 0.1.2, format1/recipe1

Публичный validator принимает согласованные0.1.0/0.1.1/0.1.2 documents. Новые outputs/CLI diagnostics имеют parser0.1.2. История и sealed bytes не мигрируют; проверка JSON не удостоверяет автора или payload. R21-01/03 приняты scoped Review22; их transport/Mach-O implementation сохранён byte-identical.

Перед каждым `GzipStream.read(n)` проверяется весь запрошенный output против оставшегося expanded+tar_overhead. Недостаточный budget даёт первичный EMITTED_LIMIT **до чтения/распаковки этого запроса**; счётчики сохраняют фактические предыдущие reads/emissions/writes, cleanup outcome отдельно. Начальный88-byte fixture при expanded1/overhead1 теперь возвращает FAILED/EMITTED_LIMIT, consumed0/emitted0/written0, publication=null, positive cleanup0. Это API narrowed-limits case; default CLI archive не предоставляет такой настройки. Chunk1…511 разрешён:512-byte header собирается из zlib/input chunks не более объявленного chunk. Conservative tail precheck сохранён: при точно исчерпанном overhead и ещё не разобранном gzip trailer возможен typed TAR_OVERHEAD_LIMIT без publication, даже у корректного archive. С достаточным trailer headroom такие chunk sizes работают.

Только историческая отрицательная форма parser0.1.0/0.1.1 может описывать уже случившийся overshoot: archive FAILED с первым exact `{code:EMITTED_LIMIT,detail:"",blocked:false}`, empty hash_scope/observations/known, null publication/manifest0, emitted>cap, **emitted≤cap+chunk** (исправлено Review23), positive consumed≤min(full_bytes,archive_bytes), parser_steps>0. Written≤expanded и≤emitted; partial/retained logical≤written, положительный cleanup0 либо существующий cleanup-unknown contract. Это диагностический факт прежней проверки после bounded zlib emission, **не успешное соблюдение лимита**. Иные causes/versions/states, произвольный или неограниченный overshoot запрещены. Parser0.1.2/0.1.3 и все observations обязаны оставаться внутри cap. Числа не обнуляются/clamp ради validation.

После canonical size≤1MiB/JSON encoding checks публичный `validate_result` выполняет document-only walk≤262144nodes/depth32, включая все nested keys/values. Недопустимые Unicode scalar code units дают стабильный Refusal RESULT_UNICODE; actual CLI — exit2/versioned diagnostic, без traceback. Глубина/сложность — RESULT_COMPLEXITY; non-JSON/cycles/nonfinite — RESULT_ENCODING; oversized/duplicates/unknown versions остаются отказами. Blanket CLI exception handler отсутствует. Корректные Unicode/non-BMP строки и escaped surrogate pairs, декодированные JSON в scalar, допустимы. Прямые Python строки с surrogate code units не нормализуются. Metadata keys по-прежнему ASCII; tensor names≤key UTF-8 bytes, GGUF string limits/encoded spans — bytes, display1024/1025 — **characters**. Валидатор читает только переданный документ и packaged schema, без payload/host/network reads.

Следующая отдельная pipeline-предпосылка после независимой приёмки должна согласовать **весь runner demand** через existing HostAuthority/IOGuard: нынешняя HostIO reservation(controllerRSS+16MiB) сама по себе не покрывает parser incremental128MiB. Второй allocator/HostIO/TLS seam в этом ремонте отсутствует. Все остальные budget/gates и future order выше сохраняются.

## Repair23 · parser/package 0.1.3, format1/recipe1

Текущий validator поддерживает coherent0.1.0/0.1.1/0.1.2/0.1.3; новые outputs/CLI diagnostics0.1.3. Только historical0.1.0/0.1.1 exact FAILED/EMITTED_LIMIT форма выше допускает `cap < emitted <= cap + chunk`. Старый reader начинал следующий bounded read при previous_emitted≤cap, а одна emission≤chunk, поэтому equality достижима. Actual unchanged0.1.0 DTO: собственный74-byte USTAR/gzip, chunk512/expanded1/overhead1023, cap1024/emitted1536/written1/positive cleanup0. Принимается его отрицательная диагностика, **не успешная распаковка/соблюдение лимита/готовность профиля**. Overshoot>chunk запрещён; остальные ограничения причины/state/kind/hash/publication/consumption/partial/retained/cleanup сохраняются. Современные0.1.2/0.1.3 и любые observations строго≤cap, archive prechecks/decompressor не менялись.

Coherent0.1.2 положительные и bounded negative reports остаются совместимыми. Смена parser_version в тестовом JSON — обозначенная mutation/version-policy control, не доказательство происхождения. Old reports копируются byte-identical; validator не исправляет их поля/counters и не переписывает sealed history. Document-only validator читает только JSON и packaged schema. Review23 принял R22-02 и original/current-parser R22-01 scoped, historical contract gate требует новой независимой приёмки. HostIO/TLS/real payload/runtime и следующие stages здесь NOT_RUN, budget0. Порядок extensions и future separate gates выше неизменен.

## Local HostIO/TLS runner · package0.2.0 (Review24)

Historical package0.2.0 added `splime_research06.runner.Runner` and `fixture_tls.TLSFixtureOrigin`.
Parser/result outputs remain0.1.3, format1/recipe1; the historical acceptance rules above are unchanged.
Earlier sections describe their historical candidates. The local prerequisite below supersedes their
statements that the HostIO/TLS seam is absent. Production transport remains unconditionally disabled.

The optional `hostio` extra now pins `splime==0.5.2.dev7` (internal Host sqlite6). Standalone parser/CLI still
needs no SDK; the runner refuses missing/incompatible SDK with a typed refusal. A trusted Python
harness supplies an already live own loopback listener, CA PEM, exact leaf DER SHA, hostname/SNI,
one literal127.0.0.1 mapping, nonce and closed paths. JSON/URL alone never grants transport access.
The caller supplies an isolated own HostAuthority; runner never opens a user/global authority.
`Runner(root, host, origin, plan)` bootstraps bounded control metadata only. `start()`, `readback()`,
explicit `resume()`, thread-safe `cancel()` and `settle()` are the local API. Construction/reopen has
no automatic payload work. All SQLite/payload calls except `cancel()` stay on the creator thread;
if a caller uses its own thread, it creates/uses/closes Runner there and joins before closing Host.
`replay()` explicitly verifies completed payload under a fresh admitted physical key; metadata-only
`readback()`/completed `resume()` do not read payload. A terminal logical state does not end a lease.
`close()` refuses unsettled/unknown physical work. Close Host only after runner/owned workers end.

Immutable plan v1 has operation `op-<32hex>`, resources1..6 (at most one archive), budget≤4MiB,
disk_cap8MiB, strict_physical_disk=false. Each resource contains id, kind, exact closed path,
bytes/sha256 of the observed full archive or prefix, full_bytes/full_sha256 separately, exact
`range` (null archive or bytes=0-N), strong etag, ordered exact `[from,status,to]` redirect edges≤3,
and entry/null. Plan digest also binds fixture endpoint/CA/leaf/nonce, parser bounds and the complete
versioned runner/resource contract. No endpoint rebind, operation replacement or debit reset on reopen.
Prefix SHA never proves the full file; archive SHA never becomes a member/runtime pin.

One existing HostIO lease covers the entire serial fetch→parse→publish/replay chain. Composite
request includes sampled controller RSS plus144MiB incremental (128MiB parser +16MiB TLS/transport/
control buffers),1000mCPU/1process, remaining additional disk peak. Requested fields/scope are stored
separately from RSS, exact-key retries do not resample. Default downloads retain16MiB/100mCPU/1process;
sqlite5 rows migrate additively without demand rewrite. Native admission/monitoring is not enforcement.

The Session ledger alone debits network: before each connection1024request+16384response-header
application credits, then expected body+1EOF before body reads. Redirect/error body is unread; every
attempt costs credit, including unknown crash credit. At most3 lifetime attempts/resource; redirects≤3;
parser attempts≤3/resource; physical intents≤8;5s work precredits with180s lifetime allowance.
Conservative application credit is not TLS/TCP/DNS wire accounting. Checkpoint deadlines and socket
timeouts are not a kernel hard wall-time guarantee. Narrow parser limits are in `runner.LIMITS`.

Private control/session/output roots must share st_dev with Host. Before grant only bounded metadata
is touched. Ledger≤1MiB+journal≤1MiB, state≤128KiB, object census≤256, input≤6×64KiB, expanded≤1MiB,
report≤64KiB/job, directory/allocation rounding charges and manifest temporary included in8MiB local
conditional disk envelope. Retained logical bytes, conditional charge, st_blocks and1GiB free reserve
are separate observations. Release does not delete/free retained bytes. Global APFS/CoW/snapshot/
metadata hard cap remains NOT_PROVEN; strict-required plans refuse. Unknown/foreign/symlink objects
are retained and block; no recursive reset. Parser filesystem errors conservatively make physical
end unknown, requiring actual controller end; positively closed transport partials use exact inode cleanup.

Resource→input→job intent commits before mkdir; job dev/inode binds before writes. Publication
intent pins exact manifest bytes/hash and own member inode/size/hash inventory before atomic link.
A lost ACK replays only that complete exact job/input/provenance, with no second tree/GET/parse.
Incomplete/unbound output stays blocked. Known closed finish failures keep guard and in-memory facts
for explicit retry; reopen requires exact root/lock lineage and positive old controller end through
existing recovery. Flock, elapsed time, PID mismatch or caller JSON are never end proof.

Run evidence/final offline composition: `artifacts/personal-local/06/20261103-runner24`.
Actual native default proof, injected faults and synthetic telemetry controls are reported separately.
This local prerequisite awaits independent acceptance. Full06 remains SOFTWARE_ONLY,5information_only/
0complete real profiles, upstream payload0, runtime/inference/quality/strict_host_total NOT_RUN,07false.
Future real CDN research/materialization still needs separate exact readiness and explicit authorization.
Extension order:07+MH→base08→independent08→HR-A→gate→HR-B→gate→09(base+MH+CO+HR)→10–18;
CO-X1 separately after09, OpenClaw19–27 after accepted18. No extension/runtime is installed here.

Disk census includes all anchored directories, control lock, Session ledger/journal/owner lock/inputs,
output lock/jobs/members/manifest/temp. Conditional credits round every regular pathname to4KiB minimum
and charge4KiB/directory; allocated bytes deduplicate inode hardlinks and sum measured st_blocks.
Logical regular-path bytes and directory logical bytes are separate. Receipt is the payload-closed
checkpoint before final settlement metadata commits, not a filesystem snapshot/hard cap. Reopen or
failed census resets only the retained-credit lower bound to zero, conservatively reserving full peak
until a fresh admitted census; lifetime debit, resources, operation and physical intents never reset.

## Review25 repair · current package0.2.2 / runner receipt2

Review25 found R25-01 and R25-02 in0.2.0; its preceding author PASS was superseded by
CHANGES_REQUIRED. The0.2.2 toolkit keeps SDK0.4.14 byte-identical and parser/result0.1.3,
format1/recipe1 unchanged. Session now records unknown physical end for both cached readers
and ordinary input writers on any close error, preserves the primary exception and refuses
further fetch/close while uncertain. Runner holds its guard/reservation until actual exact
controller end; unwinding an exception does not establish positive close.

Runner receipt `splime-research-runner/2` adds `primary_failure`, `accounting_failure`,
`retained_status`, `retained_last_checkpoint` and `reservation_credit_bytes`. Failures contain
code/type/nullable errno/blocked/phase. Final census failure is durable: with no prior failure
it becomes the operation outcome; otherwise the earlier failure/cancel ACK stays primary and
accounting_failure records the additional cause. Closed payload may settle physically despite
an inert unexpected object, which is retained without adoption/deletion. A census close error
still holds the physical lease. Such a blocker cannot disappear on readback/reopen/resume;
there is no new cleanup API and resume does no payload work for that blocker.

`retained_status` is NOT_MEASURED initially, CHECKPOINT after a successful payload-closed census,
STALE after reopening a prior checkpoint, UNKNOWN after failed/unavailable final census.
`retained` is non-null only for CHECKPOINT (before settlement metadata commits, not a current
filesystem snapshot). `retained_last_checkpoint` is explicitly historical. Zero reservation
credit is only an unproven lower bound for a future full-peak reservation, never zero retained
bytes. Lifetime application debit, result/input/job identity and physical history are preserved.

Persisted0.2.0 operations are deliberately unsupported: RUNNER_CONTRACT_INCOMPATIBLE before
any runner state write, with old ledger/budget/holds unchanged; no migration/adoption/reset.
Their historical ended state cannot establish a new physical end. Package version and receipt
contract are bound into the immutable digest. Only0.2.2 operations with the exact original
plan/capability/roots resume; changed version/digest is a typed refusal, never a new operation
masquerading as resume. Standalone historical result validation remains supported.

Delivery/reproduction: artifacts/personal-local/06/20261104-r25-repair. Author checks are separate
from independent acceptance, which remains PENDING. Earlier reports/evidence are historical.
Full06 SOFTWARE_ONLY,0complete/5information_only, MH-04 open, real payload0, runtime NOT_RUN,
07false. All four extension gates and separate explicit future research authorization remain.

Final census COMMIT/ACK failure retains its intended measurement/cause in memory and the guard.
Readback refuses RUNNER_ACCOUNTING_PERSISTENCE_PENDING until explicit settle/resume durably
retries that exact state; finish cannot turn an unsaved blocker into completed. Positive measurement
also commits before finish. After actual controller death no in-memory proof is invented: normal
exact-end recovery and fresh admitted verification apply.


## Additive staged research contract (0.3.0 / G2)

`python -I -B -m splime_research06.upstream_cli preview --plan PLAN.json` validates
the exact plan2/recipe2/receipt3 contract and bound source/installed payloads.
Preview creates no network permission. Explicit append-only header/body grants,
exact store root, existing Session lifetime ledger and HostIO admission are required.
Production HTTPS443 uses numeric DNS/connect/SNI/CA/peer checks; no query, ambient
credentials, automatic redirects/retries or GET fallback for HEAD. Unknown targets
and validators remain blockers until separately authorized observations.

Legacy small-fixture Runner contract0.2.2/receipt2 remains an additive adapter; it
does not accept staged plans. Parser/result0.1.3/format1/recipe1 are unchanged.
This is inert research, never production materialization, weight readiness or
inference. Strict physical disk/strict_host_total remain unproven and blocked.
G2 ADR, acceptance matrix and exact local delivery: artifacts/personal-local/06/20261104-upstream35.

### Review35 repair (0.3.1)

The 0.3.0 author result above is historical; independent Review35 required changes.
Current staged contracts are plan3/recipe3/control2/authorization2/receipt4. Old
plans/state/grants are rejected before mutation; no migration or budget reset.
HEAD sends no Range and requires200/full representation size/strong ETag/no
Content-Range;206 and missing facts block this strict profile. Only a separate
body grant permits GET206/exact prefix length/Content-Range/full size/If-Match.
Archive remains200/full size/full pin. No fallback/follow or automatic authority.

Public start is unsupported (`STAGED_PERFORM_REQUIRED`); resume/readback inspect
metadata only. Both replay() and perform('replay') share the durable six-bulk cap.
Explicit body reconciliation is separately admitted/charged, with no new GET/parse
for a committed input/publication. Unknown parser/setup/close end holds ownership;
the existing positive process-end recovery is required, never a logical deadline.

CLI receipt4 canonical bytes are an immutable `UNACKNOWLEDGED` record with null
exit_code/receipt_saved=false. The returned/stdout envelope carries actual exit,
receipt_saved and an ACK bound to the canonical SHA only after write/flush/fsync/
close/readback/identity. Canonical bytes do not self-acknowledge. RECORDED means a
command outcome was recorded, not successful research or task execution. Inspect
the nested runner outcome. On failed ACK cleanup may be UNKNOWN; old receipts are
never replaced, and retained current bytes never assert successful publication.

Repair evidence/ADR/handoff: artifacts/personal-local/06/20261104-r35-repair36.
Source/final-installed offline tests use explicitly synthetic Host readings and
own inert TLS fixtures. Actual preflight/native/inventory/external/inference are
NOT_RUN; full06 SOFTWARE_ONLY/MH04 OPEN/07false, pending limited Review36.

### Review36 residual lifecycle repair (0.3.2)

Review36 accepted R35-01/03/04 within their recorded scope; R35-02 required
anchor/census and compound-diagnostic repairs. Anchor tracks each newly opened
child before a single parent-close attempt. An ambiguous close is never retried:
the numeric descriptor may have been reused. Other owned handles are cleaned
independently. Unknown end is sticky across successful census and metadata reads;
only the existing positive controller-end recovery can release its Host hold.

Primary read/write failures and independent cleanup errors accumulate. Parser
result0.1.3 retains its closed three-field failure shape; a compound failure uses
JSON inside existing detail1024, with at most eight normalized close records.
Runner/CLI carry this diagnostic without replacing the primary errno. Plan3,
recipe3/control2/auth2/receipt4 remain; exact package0.3.2/payload/wheel bindings
reject old plans/state/grants before writes. No migration or resource-policy change.

Delivery: artifacts/personal-local/06/20261105-r36-repair37. Own loopback fixtures
and explicitly synthetic capacity qualify software paths only. Actual preflight,
native/inventory/external/inference remain NOT_RUN. Limited Review37 is pending;
full06 SOFTWARE_ONLY/MH04 OPEN/0complete/5information_only/upstream0/07false.

### Review37 integration residual (0.3.3)

Review37 preserved R35-01/03/04 and the concrete Review36 repairs but found a
first-input pin caller still classifying end by exception type. The shared end
classifier now honors an explicit end_unknown True/False for every primary family;
unknown remains sticky, with conservative unclassified I/O fallback. A failed pin
open proves no descriptor was returned. Known close does not create an extra hold.

Parser final cleanup remembers callback/SQLite primaries as well as filesystem
and typed refusals. Bounded diagnostics serialize DatabaseError and safe generic
type-only fallback without SQL, messages or traceback. Existing parser failure
DTO remains code/detail/blocked within detail1024/max8; no new parser format fields.
Plan3/recipe3/control2/auth2/receipt4/parser0.1.3/HostSQLite6 remain. Package0.3.3 and
exact implementation bindings reject older plans/state/grants; no migration.

Delivery: artifacts/personal-local/06/20261105-r37-repair38, pending limited Review38.
Own inert TLS/SQLite/file tests use synthetic capacity and positive child exit;
actual preflight/native/inventory/external/inference are NOT_RUN. Full06 remains
SOFTWARE_ONLY/MH04 OPEN/0complete/5information_only/upstream0/07false.

## R38-01 · parser owned-end boundary · research0.3.4

Both primary and secondary cleanup catches propagate explicit unknown only while
Workspace ownership is still active. Unmarked synchronous metadata/open errors
wait for final close; positive closure does not create a parser hold. Reader and
writer close scopes, Workspace close_unknown and existing Runner/session unknown
remain sticky. Failed/partial output and accounting blockers stay independent.
Plan3/recipe3/control2/auth2/receipt4/parser0.1.3/result1/HostSQLite6 unchanged; exact
package bindings change. Old0.3.3 plans/authority are not migrated.

Targeted seven-manifestation source/installed tests, opposite unknown/recovery,
SQLite and legacy evidence are delivered under
artifacts/personal-local/06/20261105-r38-repair39. Limited Review39 is pending; G2
and full06 remain open. No actual native/preflight/inventory/external/inference.

## Signed-CDN compatibility06 · research0.3.5 / SDK0.5.2.dev7

This section supersedes the historical staged contract descriptions above. The exact
paired build is required: plan4/recipe4/control2/authorization3/receipt4; parser0.1.3,
result1 and HostSQLite6 are unchanged. Old staged plans/operations/grants are refused
before mutation, never migrated into fresh authority or refunded. Historical receipts
remain readable as JSON/SQLite with their original selected wheels. The legacy small
fixture Runner keeps its distinct1024-byte request profile; only its SDK bridge pin
changes. It does not execute staged plans.

Staged URLs are ASCII HTTPS443, at most4096 bytes, query at most3072 bytes/32 fields,
without userinfo, fragment (including empty), control characters or backslash. SDK
secret query-name checks apply without rewriting values. Raw path+query, including
parameter order, percent-escape case, duplicates and a trailing question mark, is
preserved. Exactly `us.aws.cdn.hf.co` joins the existing SDK host allowlist; this is
no grant. Numeric peer/public DNS/TLS/SNI checks remain unchanged. Tests use their
own explicit live listener and exact synthetic target capability, never a CLI switch.

A joint serialized request limit4096 includes method/target/version, Host, identity,
Connection, optional If-Match (strong validator up to256 bytes), bounded Range and
fixture nonce up to64 characters. Individually valid URL/header fields can exceed
the joint limit; such a combination fails REQUEST_HEADER_LIMIT before credit/DNS/
connect/send. Credit is4096 request +16384 response headers =20480 per attempt,
then body size+1 before reading. The finite envelope is sum(3*(bytes+1)+7*20480),
with4HEAD nodes and3explicit GET attempts per resource, no automatic follow/retry.
Host memory/disk policy and caps are unchanged. Credits are application allowances,
not measured TLS/TCP/DNS wire usage.

Redirect301/302/303/307/308 is only an observation. A new exact-target headers grant
must bind its predecessor observation SHA; the original target uses null observation.
Body needs a separate grant bound to exact-target HEAD200/full size/strong ETag.
GET redirects refuse before body; original HEAD302 never qualifies a representation.
Repeated/unknown edges and stale/foreign grants fail. Every request remains explicit.

Private canonical authority/observation/receipt records preserve exact targets.
New stdout/human previews use SHA256+host+byte length, including nested Location and
attempts; this view does not replace the canonical receipt. Receipt4 remains immutable
UNACKNOWLEDGED until the caller receives its matching ACK SHA. Do not reconstruct an
exact target from the human view. Prior G3 spent104448 credits/6HEAD and is exhausted;
new software/planning neither reuses that grant nor asserts old signed URL freshness.
New future PLAN is DRAFT_NOT_APPROVED and requires independent Review42 followed by
separate exact fresh permissions. No production profiles or real inference qualified.
