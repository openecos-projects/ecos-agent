IR_TARGETS = {
    # v1 measures the largest absolute voltage deviation, including ground bounce.
    "maxIrDropMv": "irDropMv",
    "maxVddDropMv": "vddDropMv",
    "maxVssBounceMv": "vssBounceMv",
    "maxVddDropRatio": "vddDropRatio",
    "maxVssBounceRatio": "vssBounceRatio",
    "maxWorstVoltageDeviationRatio": "worstVoltageDeviationRatio",
}

TARGETS = {
    "targetFrequencyMhz": "frequencyMhz",
    "minSetupWnsNs": "setupWnsNs",
    "minHoldWnsNs": "holdWnsNs",
    "maxDieAreaUm2": "dieAreaUm2",
    "maxDrcCount": "drcCount",
    "maxPowerMw": "powerMw",
    **IR_TARGETS,
}
