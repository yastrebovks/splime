"""macOS file cache is reclaimable, with queue intersections counted once."""
from types import SimpleNamespace

import pytest

from spl.daemon import host_telemetry
from spl.hardware import available_memory, macos_available_memory


def sample(**changes):
    counts = {'free': 100, 'active': 600, 'inactive': 200, 'speculative': 50,
              'purgeable': 100, 'file_backed': 700, 'anonymous': 150,
              'wired': 40, 'compressor': 10}
    counts.update(changes)
    labels = {'free': 'Pages free', 'active': 'Pages active', 'inactive': 'Pages inactive',
              'speculative': 'Pages speculative', 'purgeable': 'Pages purgeable',
              'file_backed': 'File-backed pages', 'anonymous': 'Anonymous pages',
              'wired': 'Pages wired down', 'compressor': 'Pages occupied by compressor'}
    return 'Mach Virtual Memory Statistics: (page size of 1000 bytes)\n' + ''.join(
        f'{labels[key]}: {value}.\n' for key, value in counts.items() if value is not None)


def both_readers(monkeypatch, tmp_path, raw, *, total=1000000, psutil_available=350000):
    monkeypatch.setattr(host_telemetry.platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(host_telemetry, 'command', lambda args:
        str(total) if args[-1] == 'hw.memsize' else raw if args == ['/usr/bin/vm_stat'] else None)
    inventory = host_telemetry.inventory(tmp_path)['readings']['available_memory']
    sdk = available_memory(SimpleNamespace(total=total, available=psutil_available), 'Darwin', raw)
    return sdk, inventory


def test_active_file_cache_does_not_block_a_model_after_previous_runtime_end(monkeypatch, tmp_path):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample())
    assert sdk['available_bytes'] == reading['value'] == 800000
    assert reading['kind'] == 'estimated' and reading['confidence'] == 'medium'
    assert 'file-backed' in reading['source']


@pytest.mark.parametrize('external,purgeable,expected', [(700, 100, 800000),
    (200, 100, 350000), (700, 800, 950000)])
def test_intersecting_file_inactive_speculative_and_purgeable_counts_are_not_added(
        monkeypatch, tmp_path, external, purgeable, expected):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample(file_backed=external, purgeable=purgeable))
    assert sdk['available_bytes'] == reading['value'] == expected


@pytest.mark.parametrize('external', [None, '-1', 'NaN', '700oops', '1.5', '999999999999999999999'])
def test_missing_or_malformed_file_backed_count_retains_legacy_estimate(monkeypatch, tmp_path, external):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample(file_backed=external))
    assert sdk['available_bytes'] == reading['value'] == 350000
    assert reading['source'] == 'vm_stat.free+speculative+max(inactive,purgeable)'


@pytest.mark.parametrize('changes', [{'file_backed': 950}, {'file_backed': 40},
    {'active': 100}, {'wired': 400}, {'compressor': 400}, {'wired': '-1'}, {'active': 'NaN'}])
def test_incoherent_file_backed_counter_does_not_create_availability(monkeypatch, tmp_path, changes):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample(**changes))
    assert sdk['available_bytes'] == reading['value'] == 350000
    assert 'file-backed' not in reading['source']


def test_duplicate_file_backed_counter_cannot_increase_availability(monkeypatch, tmp_path):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample() + 'File-backed pages: 800.\n')
    assert sdk['available_bytes'] == reading['value'] == 350000
    assert 'file-backed' not in reading['source']


def test_nonreclaimable_and_swap_counters_are_never_added(monkeypatch, tmp_path):
    raw = sample(file_backed=200, anonymous=650) + (
        'Pages stored in compressor: 9000000.\nSwapins: 8000000.\nSwapouts: 7000000.\n')
    sdk, reading = both_readers(monkeypatch, tmp_path, raw)
    assert sdk['available_bytes'] == reading['value'] == 350000
    assert reading['kind'] == 'estimated'


def test_purgeable_is_optional_in_older_vm_stat_outputs(monkeypatch, tmp_path):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample(file_backed=None, purgeable=None))
    assert sdk['available_bytes'] == reading['value'] == 350000
    assert reading['source'] == 'vm_stat.free+speculative+inactive'


def test_file_cache_credit_requires_known_physical_capacity():
    parsed = macos_available_memory(sample(), None)
    assert parsed['available_bytes'] == 350000 and parsed['file_backed_bytes'] is None


@pytest.mark.parametrize('change', ['zero_page', 'negative_page', 'missing_free', 'duplicate_free'])
def test_invalid_base_snapshot_uses_existing_reader_fallbacks(monkeypatch, tmp_path, change):
    raw = sample()
    if change == 'zero_page':
        raw = raw.replace('1000 bytes', '0 bytes')
    elif change == 'negative_page':
        raw = raw.replace('1000 bytes', '-1000 bytes')
    elif change == 'missing_free':
        raw = raw.replace('Pages free: 100.\n', '')
    else:
        raw += 'Pages free: 100.\n'
    sdk, reading = both_readers(monkeypatch, tmp_path, raw)
    assert sdk['available_bytes'] == 350000
    assert reading['value'] is None and reading['kind'] == 'unknown'


def test_sdk_preserves_the_independent_psutil_sample_and_physical_bound(monkeypatch, tmp_path):
    sdk, reading = both_readers(monkeypatch, tmp_path, sample(), psutil_available=900000)
    assert sdk['available_bytes'] == 900000 and reading['value'] == 800000
    sdk, _ = both_readers(monkeypatch, tmp_path, sample(), psutil_available=1100000)
    assert sdk['available_bytes'] == 1000000


def test_pure_parser_does_not_execute_commands_or_change_linux_reading(monkeypatch):
    import spl.hardware as hardware_module
    def forbidden(*args, **kwargs):
        raise AssertionError('A pure parse or Linux reading must not execute vm_stat.')
    monkeypatch.setattr(hardware_module, '_read', forbidden)
    assert macos_available_memory(sample(), 1000000)['available_bytes'] == 800000
    memory = SimpleNamespace(total=1000000, available=123000)
    assert available_memory(memory, 'Linux', sample()) == {
        'total_bytes': 1000000, 'available_bytes': 123000, 'purgeable_bytes': None,
        'availability_method': 'psutil.available'}
