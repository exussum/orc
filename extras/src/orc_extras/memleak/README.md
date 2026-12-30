# memleak

Tracks where the process's memory grows, hour by hour.

## Setup

1. Add `plugin 'Memory Leak' orc_extras.memleak --section system` to `config.ccfg`.
2. Copy `examples/configs/memleak.ccfg` to `plugins/orc_extras/memleak.ccfg` beside it.
3. Open the System page and press **Memory Leak**.

## Settings

| Setting           | Meaning                                              |
|-------------------|------------------------------------------------------|
| `threshold_kb`    | Rows that grew less than this since boot are dropped |
| `snapshot_minute` | Minute of every hour the snapshot runs               |

## What it does

- Turns on `tracemalloc` at setup and takes a snapshot at boot and once an hour, keeping the last 48 in orc's database. A restart clears them. Locations holding less than 1 KB are left out.
- Groups allocations by file and line, folding the import machinery (`importlib`, `abc`, `enum`, `dataclasses`, `re`) into one row.
- Ranks rows by how many hourly intervals they grew in, then by KB per hour, and drops rows under the threshold since boot. A one-time import grows in one interval; a leak grows in most of them.

## Totals

The line under the sample count shows the process RSS, what `tracemalloc` sees of the Python heap, and `tracemalloc`'s own bookkeeping, each with growth since boot. RSS climbing while the heap stays flat means the growth is in a native library.

## Columns

| Column     | Meaning                                           |
|------------|---------------------------------------------------|
| Location   | File and line of the allocation                   |
| KB         | Current size                                      |
| KB/h       | Growth since boot divided by hours since boot     |
| Grown      | Intervals the row grew in, out of intervals kept  |
| Since boot | Growth since the first snapshot                   |

The raw rows are at `/api/memleak/memory/`.
