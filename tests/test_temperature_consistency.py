from dataclasses import replace

import pytest

from foundrychem.charge_correction.analysis import (NO_COMMON, OUT_OF_SUPPORT, common_bench_units,
                                                     dose_units, heat_disposition, temperature_consistency)
from foundrychem.charge_correction.contracts import CorrectionBatch
from foundrychem.charge_correction.service import correction_plan
from foundrychem.heat_release.analysis import proof_signature, verify_release
from foundrychem.heat_release.contracts import ReleaseAssay
from foundrychem.material_grade.analysis import material_balance
from foundrychem.material_grade.contracts import BatchMaterial
from foundrychem.pipeline import run


RULES={"gain":10.0,"step":3,"limit":45}
SI_RULES={"gain":10.0,"step":3,"limit":45}


def reading(heat,element,state,deficit,space,mass=100,grade="G"):
    return CorrectionBatch(heat,element,grade,state,deficit,space,mass,0.5)


def ticket(trace,*,heat="H",temp=1400,mass=100,received=1,lot="L",certificate="C",grade="G"):
    return BatchMaterial.parse(dict(trace=trace,heat=heat,feed_type="回炉料",lot=lot,certificate=certificate,
                                    mass_kg=mass,grade=grade,melt_temp=temp,reclaim_ratio=.2,
                                    received=received,valid_from=1,valid_to=30))


def test_shared_quantity_covers_largest_deficit_and_tightest_space():
    small=reading("H","Si","成分下界偏低",.7,1.3)
    other=reading("H","Si","成分下界偏低",.2,1.3)
    merged=temperature_consistency([small,other],RULES)
    assert merged["state"]=="成分下界偏低"
    assert merged["deficit"]==pytest.approx(.7)
    assert merged["space"]==pytest.approx(1.3)
    assert common_bench_units([small,other],10,3)==(9,12)


def test_each_reading_dosable_but_no_common_step_is_held():
    wide=reading("H","Si","成分下界偏低",.7,1.3)
    narrow=reading("H","Si","成分下界偏低",.2,.7)
    assert dose_units(wide.deficit,wide.space,100,10,3)==(9,12)
    assert dose_units(narrow.deficit,narrow.space,100,10,3)==(3,6)
    merged=temperature_consistency([wide,narrow],RULES)
    assert merged["state"]==NO_COMMON
    assert merged["deficit"]==0 and merged["space"]==0


def test_disagreeing_readings_still_approve_the_feasible_common_dose():
    # no halt merely because the readings disagree
    a=reading("H","Si","成分下界偏低",.3,.9)
    b=reading("H","Si","成分下界偏低",.25,.8)
    merged=temperature_consistency([a,b],RULES)
    assert merged["state"]=="成分下界偏低"
    required,safe=common_bench_units([a,b],10,3)
    assert required<=safe


def test_averaging_temperature_would_overdose_the_tightest_reading():
    tight=reading("H","Si","成分下界偏低",.02,.65)
    loose=reading("H","Si","成分下界偏低",.7,1.3)
    assert dose_units(tight.deficit,tight.space,100,10,3)==(3,6)
    assert dose_units(loose.deficit,loose.space,100,10,3)==(9,12)
    assert temperature_consistency([tight],SI_RULES)["space"]==pytest.approx(.65)
    assert temperature_consistency([loose],SI_RULES)["space"]==pytest.approx(1.3)
    assert temperature_consistency([tight,loose],SI_RULES)["state"]==NO_COMMON


@pytest.mark.parametrize("state",["历史工况外复验","验证炉次不足","成分上界超差"])
def test_blocking_reading_suspends_the_element(state):
    merged=temperature_consistency([reading("H","Si",state,0,0)],SI_RULES)
    assert merged["state"]==state
    assert merged["deficit"]==0 and merged["space"]==0


def test_out_of_support_reading_suspends_whole_heat():
    assert heat_disposition("成分下界偏低",out_of_support=True,no_common=False)==OUT_OF_SUPPORT
    assert heat_disposition("成分下界偏低",out_of_support=True,no_common=True)==OUT_OF_SUPPORT
    assert heat_disposition("成分下界偏低",out_of_support=False,no_common=True)==NO_COMMON
    assert heat_disposition("成分下界偏低",out_of_support=False,no_common=False)=="成分下界偏低"
    # a more specific element hold stays visible rather than being relabelled
    assert heat_disposition("台内重复性不合格",out_of_support=True,no_common=True)=="台内重复性不合格"


def test_whole_heat_holds_bench_and_delivery_when_no_common_quantity_exists():
    # Si has no shared dose, so the whole heat must stay off the bench even
    # though Mn alone would be dosable.
    si_wide=reading("H","Si","成分下界偏低",.7,1.3)
    si_narrow=reading("H","Si","成分下界偏低",.2,.7)
    si_merged=temperature_consistency([si_wide,si_narrow],RULES)
    assert si_merged["state"]==NO_COMMON
    mn=reading("H","Mn","成分下界偏低",.5,1.0)
    states=[heat_disposition(si_merged["state"],out_of_support=False,no_common=True),
            heat_disposition(mn.state,out_of_support=False,no_common=True)]
    assert states==[NO_COMMON,NO_COMMON]
    work=[replace(si_wide,state=states[0],deficit=0,space=0),
          replace(mn,state=states[1],deficit=0,space=0)]
    plan,used=correction_plan(work,{"Mn":dict(gain=10,step=3,limit=45),"Si":RULES},100)
    assert used=={}
    assert all(row["approved_units"]==0 for row in plan)
    verdict=[dict(heat="H",element="Si",grade="G",approved_units=0,reason=NO_COMMON),
             dict(heat="H",element="Mn",grade="G",approved_units=0,reason=NO_COMMON)]
    release=[dict(release="R-Si",heat="H",element="Si",result_pct=1.7,minute=1,observed_day=1,
                  actual_units=0,signer="s"),
             dict(release="R-Mn",heat="H",element="Mn",result_pct=.8,minute=1,observed_day=1,
                  actual_units=0,signer="s")]
    readings=[ReleaseAssay.parse(row) for row in release]
    results=verify_release(readings,verdict,{("G","Si"):(1.5,1.9),("G","Mn"):(.7,.9)},2)
    assert {row["state"] for row in results}=={"需质检员解除挂起"}


def test_late_temperature_reading_does_not_participate_before_arrival():
    early=ticket("T-1",temp=1400,received=5)
    late=replace(early,trace="T-2",melt_temp=1830,received=9)
    totals,_=material_balance([early,late],6)
    assert totals[0]["melt_temps"]==(1400.0,)
    after,_=material_balance([early,late],9)
    assert after[0]["melt_temps"]==(1400.0,1830.0)


def test_final_estimate_covers_every_valid_temperature_reading():
    report=run(100)
    estimates={}
    for row in report["stages"][2]["records"]:
        if "终检估算" in row:
            estimates.setdefault((row["炉次"],row["元素"]),[]).append(row["终检估算"])
    for row in report["rows"]:
        if "estimate_low" not in row:
            continue
        key=(row["heat"],row["element"])
        values=estimates[key]
        assert min(values)>=row["estimate_low"]-1e-6
        assert max(values)<=row["estimate_high"]+1e-6
        assert set(row["melt_temps"])<=set(report["temperature_snapshot"][row["heat"]])


def test_upstream_temperature_reading_moves_the_run_fingerprint():
    report=run(100)
    assert report["temperature_snapshot"]["HJ-05"]==[1400.0,1401.0]
    baseline=proof_signature({"melt_temps":report["temperature_snapshot"]},["a"],report["stages"][-1]["records"])
    changed=dict(report["temperature_snapshot"])
    changed["HJ-05"]=[1400.0,1420.0]
    updated=proof_signature({"melt_temps":changed},["a"],report["stages"][-1]["records"])
    assert baseline!=updated
