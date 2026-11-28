from collections import Counter
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN
from .contracts import CorrectionBatch


def dose_units(deficit, space, mass_kg, increments_per_kg, step):
    if increments_per_kg<=0 or step<1:
        raise ValueError("SCALE_STEP_INVALID")
    increment=Decimal(str(increments_per_kg))*Decimal(step)
    goal=Decimal(str(deficit))*Decimal(str(mass_kg))
    allowed=Decimal(str(space))*Decimal(str(mass_kg))
    needed=int((goal/increment).to_integral_value(rounding=ROUND_CEILING))*step
    maximum=int((allowed/increment).to_integral_value(rounding=ROUND_DOWN))*step
    return needed, maximum


def bench_units(row, increments_per_kg, step):
    return dose_units(row.deficit,row.space,row.mass_kg,increments_per_kg,step)


def common_bench_units(variants, increments_per_kg, step):
    """One step-aligned dose admissible under every temperature reading.

    A heat is dosed once even when its material batches disagree on the melt
    temperature.  The dose has to reach the largest deficit and still stay
    inside the tightest remaining space, so averaging the readings is not
    sufficient.
    """
    required=0
    safe=None
    for row in variants:
        needed, allowed=bench_units(row,increments_per_kg,step)
        required=max(required,needed)
        safe=allowed if safe is None else min(safe,allowed)
    return required, 0 if safe is None else safe


DOSING_STATES={"成分下界偏低","合格区间"}
OUT_OF_SUPPORT="历史工况外复验"
NO_COMMON="测温不一致无共同用量"
BLOCKING_ORDER=("历史工况外复验","验证炉次不足","成分上界超差")


def temperature_consistency(variants, rules):
    """Merge the per-temperature readings of one heat element.

    ``variants`` is the same element measured under every valid material
    temperature.  A single charge quantity has to satisfy them all: it must
    cover the largest deficit and fit inside the tightest space.  When every
    reading has a supplementation method of its own but their step-aligned
    ranges do not overlap, no common quantity exists and the heat is not
    allowed to occupy a bench.
    """
    if not variants:
        raise ValueError("TEMPERATURE_VARIANTS_EMPTY")
    blocking=[row.state for row in variants if row.state not in DOSING_STATES]
    if blocking:
        state=next((name for name in BLOCKING_ORDER if name in blocking),blocking[0])
        return dict(state=state,deficit=0.0,space=0.0)
    if len(variants)==1:
        row=variants[0]
        return dict(state=row.state,deficit=row.deficit,space=row.space)
    pairs=[bench_units(row,rules["gain"],rules["step"]) for row in variants]
    if any(needed>allowed for needed,allowed in pairs):
        return dict(state="最小称量超过安全余量",deficit=0.0,space=0.0)
    required,safe=common_bench_units(variants,rules["gain"],rules["step"])
    if required>safe:
        return dict(state=NO_COMMON,deficit=0.0,space=0.0)
    return dict(state="成分下界偏低" if required else "合格区间",
                deficit=max(row.deficit for row in variants),
                space=min(row.space for row in variants))


def heat_disposition(state, *, out_of_support, no_common):
    """Whole-heat override applied after per-element consistency merging.

    Any reading outside the historical operating envelope suspends the entire
    heat.  A heat whose supplementation has no shared step-aligned quantity
    also stays off the bench and cannot be handed over.  A more specific hold
    already found on the element (lab conflict, incomplete coverage) is kept
    as the visible reason; the heat is suspended either way.
    """
    if state not in DOSING_STATES:
        return state
    if out_of_support:
        return OUT_OF_SUPPORT
    if no_common:
        return NO_COMMON
    return state


def correction_plan(records, config, total_allowance):
    if total_allowance<0:
        raise ValueError("NEGATIVE_BATCH_ALLOWANCE")
    used=Counter()
    key_counts=Counter((row.heat,row.element) for row in records)
    spent=0
    ledger=[]
    for row in sorted(records,key=lambda x:(-x.priority,x.heat,x.element)):
        approved=0
        if key_counts[(row.heat,row.element)]>1:
            state="重复纠偏申请"
        elif row.state!="成分下界偏低":
            state=row.state
        elif row.element not in config:
            state="未配置纠偏称"
        else:
            rules=config[row.element]
            required, safe=bench_units(row,rules["gain"],rules["step"])
            if required>safe:
                state="最小称量超过安全余量"
            elif required+spent>total_allowance or required+used[row.element]>rules["limit"]:
                state="纠偏称量额度不足"
            else:
                approved=required
                spent+=approved
                used[row.element]+=approved
                state="已批准复验" if approved else "无需纠偏"
        ledger.append(dict(heat=row.heat,element=row.element,grade=row.grade,approved_units=approved,reason=state))
    return ledger, dict(used)
