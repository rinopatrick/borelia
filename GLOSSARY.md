# Borelia

Subsurface well-log interpretation, quality control, correlation, and evaluation workbench.

## Language

### Stratigraphy & Correlation

**Formation Top**:
A depth pick accepted by a geologist marking a stratigraphic boundary on a single well.
_Avoid_: Top marker, predicted top

**Projection Candidate**:
An unaccepted target depth proposed by cross-well projection for geological review, never stored as a **Formation Top** without explicit acceptance.
_Avoid_: Projection marker, auto-picked top, match

**Abstention**:
An explicit refusal by cross-well projection to emit a **Projection Candidate**, accompanied by a typed reason and no target depth.
_Avoid_: Empty match, null pick, miss

**Correlation Tie**:
An explicit depth-to-depth link connecting two wells across a cross-section.
_Avoid_: Projection, auto-match

### Depth & Surveys

**Deviation Survey**:
An unversioned wellbore inclination and azimuth table with no guaranteed vertical datum or log-depth registration provenance.
_Avoid_: Reference survey

**Reference Survey**:
A versioned, datum-referenced mapping from a well's measured depth to TVDSS with verified measured-depth registration, distinct from a **Deviation Survey**.
_Avoid_: Trajectory
