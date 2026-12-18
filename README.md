[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=S2-group_android-runner&metric=alert_status)](https://sonarcloud.io/dashboard?id=S2-group_android-runner)
[![Build Status](https://travis-ci.org/S2-group/android-runner.svg?branch=master)](https://travis-ci.org/S2-group/android-runner)
[![Coverage Status](https://coveralls.io/repos/github/S2-group/android-runner/badge.svg?branch=master)](https://coveralls.io/github/S2-group/android-runner?branch=master&service=github)
# Android Runner
Android Runner (AR) is a tool for automatically executing measurement-based experiments on native and web apps running on Android devices.

The following scientific publication gives an overview about the main components, plugins, and configurations of Android Runner (as of 2020): [A-Mobile 2020 publication](https://github.com/S2-group/android-runner/blob/master/documentation/A_Mobile_2020.pdf)  

A complete tutorial on how to use Android Runner is available in the following YouTube playlist: [Android Runner Tutorials](https://www.youtube.com/watch?v=-ZXT176ljjI&list=PLLbZZOioDh3P50WcYbuBMZEJokJH3ZONr).

As visualized below, Android Runner consists of the following components:
- **Experiment orchestrator**: Is in charge of executing the whole experiment according to the experiment configuration provided by the user.
- **Devices manager**: Is responsible for providing a layer of abstraction on the low-level operations involving the Android devices.
- **Progress manager**: Keeps track of the execution of each run of the experiment.
- **Plugin handler**: Provides a set of facilities for managing the profilers and an extension point that third-party developers can use for integrating their own measurement tools into Android Runner.

<p align="center">
<img src="./documentation/overview.jpg" alt="Overview of Android Runner" width="500"/>
</p>

## Table of Contents
- [How to Cite Android Runner](#how-to-cite-android-runner)
- [Setup](#setup)
- [Quick Start](#quick-start)
- [Thermal Gate](#thermal-gate)
- [Structure](#structure)
  - [devices.json](#devicesjson)
  - [Experiment Configuration](#experiment-configuration)
- [Plugin Profilers](#plugin-profilers)
- [Experiment Continuation](#experiment-continuation)
- [Compatible Devices](#compatible-devices)

## How to Cite Android Runner

If Android Runner is helping your research, consider to cite it as follows, thanks!

``` 
@inproceedings{A_Mobile_2020,
  title={{A Framework for the Automatic Execution of Measurement-based Experiments on Android Devices}},
  author={Ivano Malavolta and Eoin Martino Grua and Cheng-Yu Lam and Randy de Vries and Franky Tan and Eric Zielinski and Michael Peters and Luuk Kaandorp},
  booktitle={35th IEEE/ACM International Conference on Automated Software Engineering Workshops (ASEW '20)},
  year={2020},
  url= {https://github.com/S2-group/android-runner/blob/master/documentation/A_Mobile_2020.pdf},
  organization={ACM}
}
```

## Setup
Instructions can be found [here](https://github.com/S2-group/android-runner/wiki/Setup). Instructions for specific plugins are included in the plugins' READMEs.

## Quick Start
To run an experiment, run:
```bash
python3 android-runner path_to_your_config.json
```
Example configuration files can be found in the subdirectories of the `examples` directory.

**More information about the specifics of Android Runner and use cases can be found in the [Wiki tab](https://github.com/S2-group/android-runner/wiki).**

## Thermal Gate
A device that is thermally throttled runs slower and draws a different amount of power, so runs that start on a hot device are not comparable with runs that start on a cool one. When the thermal gate is enabled, Android Runner checks the device before every run, before the subject is launched and before profiling starts. It reads Android's own thermal status with `adb shell dumpsys thermalservice` (0 none, 1 light, 2 moderate, 3 severe, 4 critical, 5 emergency, 6 shutdown). While the status is above the allowed maximum, the device rests with its screen off and the status is read again at every poll interval. The run starts as soon as the device has cooled, or when the timeout expires, in which case a warning is logged. The gate never stops an experiment: if the thermal status cannot be read (Android 9 or lower), a warning is logged and the run starts without waiting.

Enable it when consecutive runs heat the device, for example in energy or performance experiments with many repetitions or long runs. The thermal status requires Android 10 (API level 29) or higher.

| Option | Default | Description |
| --- | --- | --- |
| `thermal_gate_enabled` | `false` | Enables the thermal gate. When `false`, nothing is read from the device and nothing is written. |
| `thermal_gate_max_status` | `1` | Highest thermal status (0 to 6) at which a run may start. The default rests the device at moderate throttling or worse; light throttling is common on a device under load. |
| `thermal_gate_poll_interval_seconds` | `60` | Seconds between two readings while the device rests. |
| `thermal_gate_timeout_seconds` | `600` | Maximum seconds to wait before the run starts anyway. `0` only records the thermal state. |
| `thermal_gate_screen_off` | `true` | Turns a lit screen off during a rest and back on before the run, because a lit screen keeps heating the device. A screen that is already off is left off, so the run starts in the screen state it arrived in. Set it to `false` for experiments that must not change the screen state. The device should have no lock screen (set to None), otherwise it shows the lock screen after a rest. |

```json
"thermal_gate_enabled": true,
"thermal_gate_max_status": 1,
"thermal_gate_poll_interval_seconds": 60,
"thermal_gate_timeout_seconds": 600
```

Every gate decision is logged, and one row per run is appended to `thermal_gate.csv` in the experiment's output directory, next to `experiment.log`. The columns are `timestamp`, `device`, `subject`, `browser` (web experiments only), `run`, `status_on_arrival`, `skin_temperature_on_arrival` and `cpu_temperature_on_arrival` (the hottest skin and CPU sensors in °C, when the device reports them), `seconds_waited`, `status_at_start`, and `cooled` (`true`, `false` when the timeout expired, or `unavailable`). Use it to analyse or exclude runs that started thermally throttled. When an experiment is continued with `--progress`, rows are appended to the same file, so a run that was interrupted may appear twice; the `timestamp` tells them apart.
