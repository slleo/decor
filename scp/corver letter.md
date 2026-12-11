December 9, 2026

To the Software Track Editors
Science of Computer Programming
Elsevier

Subject: Submission of Original Software Publication: DECOR, a Declarative Workflow Engine for Reproducible Laboratory Automation

Dear Editors,

We submit our manuscript, "DECOR: A Declarative Workflow Engine for Reproducible Laboratory Automation," for consideration as an Original Software Publication in the Software Track of Science of Computer Programming.

DECOR addresses a well-recognized gap in laboratory automation: the lack of tools that provide deterministic, concurrent orchestration of heterogeneous physical instruments over unreliable communication links. While computational workflow engines like CWL and Nextflow standardize stateless pipeline execution, and laboratory frameworks such as ChemOS and PyLabRobot target benchtop synthesis, none offer built-in temporal swimlane arbitration over shared half-duplex buses with autonomous transient link-drop replay.

Our contribution is methodological and has two parts. First, DECOR expresses multi-instrument workflows as declarative JSON mission files, checked by a dependency-free static validator before hardware is actuated. Second, its simulation backend shares the scheduling and persistence code with physical runs, enabling researchers and reviewers to reproduce the execution behavior on a standard workstation.

The source code, JSON Schema, static validator, unit tests, and the manuscript_mission benchmark are openly available under the MIT License. This work has been evaluated in simulation, on a laboratory test bench, and during an at-sea deployment on a research vessel.

Thank you for your time and consideration.

Sincerely,

Yingfei Gong
Ningbo Institute of Materials Technology and Engineering, Chinese Academy of Sciences
Ningbo 315201, China
gongyf@nimte.ac.cn
