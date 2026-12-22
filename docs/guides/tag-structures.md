# Tag Structures

Advanced patterns for UDTs, named arrays, and block configuration. For basic tag and UDT usage, see [Core Concepts](../getting-started/concepts.md).

## UDT naming

A singleton UDT (`count=1`) generates compact tag names with no instance number:

```python
class MotorType(UDT):
    Running: Bool
    Speed: Int
Motor = MotorType()

# Tags: Motor_Running, Motor_Speed
```

With `count > 1`, tags are numbered by instance:

```python
class PumpType(UDT):
    Running: Bool
    Flow: Real
Pump = PumpType(count=3)

# Tags: Pump1_Running, Pump1_Flow, Pump2_Running, ...
```

If you want numbered names even for a singleton, use `always_number=True`:

```python
class HeaterType(UDT):
    On: Bool
    Temp: Real
Heater = HeaterType(count=1, always_number=True)

# Tags: Heater1_On, Heater1_Temp (not Heater_On)
```

This is useful when your naming convention requires consistency across singletons and counted structures.

## Field options

Plain annotations give you the type default (0 for `Int`, `False` for `Bool`, etc.). `Field` lets you override:

```python
class AlarmType(UDT):
    Priority: Int = Field(default=100)
    Active: Bool
    TripCount: Int
    Latched: Bool = Field(retentive=True)
Alarm = AlarmType(count=3)
```

A retentive field keeps its value through STOP→RUN. A field is retentive as its type is (every type but `Bool`), with two exceptions:

- A default turns retentive off, zero included. `Priority` goes back to 100 at each STOP→RUN, and `TripCount` keeps its count.
- `retentive=` in the field decides, whatever the type or the default says.

A field with both a default and `retentive=True` starts at zero, because a CLICK never loads the initial value of a retentive address. The same rules hold for tags, named arrays and block slots.

You can also assign a plain literal as a default:

```python
class ConfigType(UDT):
    Mode: Int = 2
    Threshold: Real = 75.0
Config = ConfigType()
```

An operator's change to `Config.Threshold` lasts until the next STOP→RUN. To keep the change, declare the field without a default and set the first value from the HMI.

### Per-instance sequences with auto()

`auto()` generates a different default for each instance. This is useful for IDs and addresses:

```python
class AlarmType(UDT):
    Id: Int = auto(start=10, step=5)
    Active: Bool
Alarm = AlarmType(count=3)

# Alarm[1].Id defaults to 10
# Alarm[2].Id defaults to 15
# Alarm[3].Id defaults to 20
```

`auto()` only works on numeric types: `Int`, `Dint`, `Word`. It counts as a default, so the field is not retentive.

## Named arrays

A named array is a structure whose fields all share one `TagType`. Subclass `NamedArray`, pass the type as `base_type`, and declare the fields as class attributes (not annotations):

```python
from pyrung import Field, Int, NamedArray

class SensorType(NamedArray, base_type=Int):
    Reading = Field()
    Setpoint = 100
Sensor = SensorType(count=4)
```

This creates 4 instances, each with an `Int`-typed `Reading` and `Setpoint`. `Field()` declares a field with no default, so `Reading` is retentive. `Setpoint` goes back to 100 at each STOP→RUN. Access works the same as UDTs:

```python
Sensor[1].Reading   # first sensor's reading
Sensor[3].Setpoint  # third sensor's setpoint
```

### Selecting whole instances

You can select one or more complete instances as a contiguous `BlockRange`. This works with both dense and sparse layouts. The stride is known, so instance boundaries are always well-defined:

```python
class RecipeProfileType(NamedArray, base_type=Int):
    MixSeconds = Field()
    HoldSeconds = Field()
    TargetTemp = Field()
RecipeProfile = RecipeProfileType(count=3)

RecipeProfile.instance(2)              # one complete profile
RecipeProfile.instance_select(1, 2)    # the first two profiles
```

This is useful with range-based instructions such as `blockcopy()` and `fill()`:

```python
blockcopy(RecipeProfile.instance(2), ds.select(201, 203))
fill(0, RecipeProfile.instance_select(1, 2))
```

For sparse layouts the returned `BlockRange` spans the full stride (including gap slots), while the tag list contains only the named fields.

### Stride

`stride` controls how many hardware slots each instance spans. When stride exceeds the field count, the extra slots are gaps:

```python
class DataPackType(NamedArray, base_type=Int, stride=4):
    Id = auto()
    Value = Field()
DataPack = DataPackType(count=2)
```

Instance 1 occupies slots 1–4 and instance 2 occupies slots 5–8. Only slots 1–2 and 5–6 hold named fields. Slots 3–4 and 7–8 are gaps. This matters when mapping to hardware with fixed slot widths.

## Several structures from one class

Each call of the class makes a new structure with its own tags. The structure takes its name from the variable that you assign it to:

```python
class MotorType(UDT):
    Running: Bool
    Speed: Int
Pump = MotorType(count=2)   # Pump1_Running, Pump1_Speed, ...
Fan = MotorType(count=4)    # Fan1_Running, Fan1_Speed, ...
```

To name a structure that is not assigned to a variable, pass the name first: `MotorType("Pump", count=2)`.

The call of a named array can also override the stride of its class:

```python
class SlotType(NamedArray, base_type=Int, stride=3):
    Id = auto()
    Value = Field()
Slot = SlotType(count=2)
WideSlot = SlotType(count=2, stride=5)
```

### Flag overrides

The call takes flags. Each flag reaches every field tag:

```python
BinACounter = Counter("BinACounter", public=True)
```

Available flags: `readonly`, `external`, `final`, `public`. See [Tag flags](#tag-flags) for details.

## Mapping to hardware

Named arrays can map their interleaved layout onto a hardware block range with `.map_to()`:

```python
from pyrung.click import ClickBlocks

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

class ChannelType(NamedArray, base_type=Int, stride=2):
    Id = auto()
    Value = Field()
Channel = ChannelType(count=3)

entries = Channel.map_to(ds.select(101, 106))
```

This maps:

- Channel[1].Id → DS101, Channel[1].Value → DS102
- Channel[2].Id → DS103, Channel[2].Value → DS104
- Channel[3].Id → DS105, Channel[3].Value → DS106

The target range must have exactly `count * stride` addresses. Each instance claims `stride` consecutive slots, with fields filling from the front and gaps (if any) at the end.

For UDTs, use `TagMap` to map individual field blocks. See the [CLICK Dialect](../dialects/click.md) guide.

## Block configuration

Blocks support per-slot overrides for name, retentive policy, default value, and comment. All configuration must happen **before** you index the slot (before the tag is created). The unified `slot()` method handles inspection, configuration, and reset.

### Configuring slots

```python
ds = Block("DS", TagType.INT, 1, 100)

# Name a slot
ds.slot(1, name="SpeedCommand")
ds.slot(2, name="SpeedFeedback")

ds[1].name   # "SpeedCommand"
ds[2].name   # "SpeedFeedback"
ds[3].name   # "DS3" (default)

# Give a slot a default, which also makes it non-retentive
ds.slot(10, default=999)

# Keep a slot's value through STOP→RUN
ds.slot(11, retentive=True)

# Configure a range (retentive and default only)
ds.slot(20, 30, retentive=True)
```

Range configuration applies to all valid addresses in the inclusive window. For sparse blocks, it only affects addresses within the block's valid ranges.

### default_factory

Set a function that computes defaults by address when creating a block:

```python
ds = Block("DS", TagType.INT, 1, 10, default_factory=lambda addr: addr * 10)

ds[1].default   # 10
ds[5].default   # 50
```

Per-slot overrides from `slot()` take precedence over `default_factory`. On a block with `retentive=True`, every slot from the factory starts at the type's zero.

### Inspecting slots

`slot()` without configuration kwargs returns a live `SlotView` and does not create the tag:

```python
sv = ds.slot(10)

sv.name                 # Effective tag name
sv.retentive            # Effective retentive policy
sv.default              # Default as written (a retentive slot starts at zero)
sv.name_overridden      # True if name was overridden
sv.retentive_overridden # True if retentive was overridden
sv.default_overridden   # True if default was overridden
```

The `*_overridden` flags tell you whether a value comes from an explicit override or from the block's inherited defaults.

### Resetting overrides

```python
ds.slot(10).reset()        # Clear all overrides for slot 10
ds.slot(20, 30).reset()    # Clear all overrides for range 20–30
```

## Choice labels

Use `choice()` when a label should produce the tag's stored value rather than a
text literal:

```python
State = Int(choices={0: "IDLE", 1: "RUNNING", 2: "FAULTED"})

with rung(State == State.choice("IDLE")):
    copy(State.choice("RUNNING"), State)

assert State.value == State.choice("RUNNING")
```

Comparisons also accept the shorter `State == "IDLE"` form. The explicit form
works in writes and assertions, and CLICK reverse codegen uses it when nickname
metadata supplies a matching choice label.

## Tag flags

Tags carry flags that control validation and presentation. Three semantic flags are enforced by [ladder lints](ladder-lints.md). One metadata flag marks the tags that matter to the operator.

### Semantic flags

```python
SizeThreshold = Int(default=100, readonly=True)    # zero writers after startup
HmiSetpoint   = Int(external=True)   # written outside the ladder
FilteredVal   = Int(final=True)      # exactly one writer
```

**`readonly`** — the tag is initialized from its declared default and never written again. The `TAG_READONLY_WRITE` validator flags any write site. The stuck-bits validator skips readonly tags.

**`external`** — something outside the ladder (HMI, SCADA, comms) is the writer. The stuck-bits validator treats the external source as satisfying the missing latch or reset side. `plc.recovers()` returns `'external'` instead of `False`.

**`final`** — exactly one instruction in the ladder may write this tag. The `TAG_FINAL_MULTIPLE_WRITERS` validator flags any tag with more than one write site, regardless of mutual exclusivity.

`readonly` + `final` and `readonly` + `external` are mutually exclusive and raise `ValueError` at construction. `external` + `final` is allowed (one ladder writer plus external writers).

### Metadata flag

```python
Running = Bool(public=True)          # operator-facing status
State   = Int(choices=SortState, public=True)
```

**`public`** — part of the intended API surface. Examples are setpoints, mode commands, alarms and key status bits. The VS Code Data View shows a **P** badge and provides a **Public** filter checkbox to hide plumbing tags. It has no validator consequence.

The absence of `public` means plumbing. A plumbing tag is not hidden and not forbidden, just not the featured interface. This is the same convention as Python's `foo` vs `_foo`.

### Flags on structures

Flags that you pass to the call of a `UDT` or `NamedArray` class apply to every field. A field can override them with `Field()`:

```python
class CmdType(UDT):
    Speed: Int                              # inherits external=True, public=True
    Mode: Int = Field(external=False)       # overrides: ladder writes this one
Cmd = CmdType(external=True, public=True)

class SortStateType(NamedArray, base_type=Int, stride=4):
    IDLE = 0
    DETECTING = 1
SortState = SortStateType(readonly=True)
```

A timer or counter takes the same flags in its call:

```python
BinACounter = Counter("BinACounter", public=True)
```

### CLICK comment convention

All flags round-trip through the CLICK nickname CSV comment parser using bracket syntax:

```
[readonly]
[external]
[final]
[public]
[readonly, choices=Off:0|On:1]
[choices=Bool]
```

Use `[choices=Bool]` for int-backed boolean fields stored in CLICK register memory. It round-trips as the same metadata as `choices={0: "False", 1: "True"}` and replaces the longer `[choices=False:0|True:1]` spelling on export.
