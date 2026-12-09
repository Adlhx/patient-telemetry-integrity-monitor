# BIDMC secondary dataset upload and replay

## Upload location

Sign in to the localhost dashboard as an administrator or lab operator. In the left sidebar, expand **Research → Secondary Dataset Management**. Open a recording on the [BIDMC PPG and Respiration Dataset v1.0.0 page](https://physionet.org/content/bidmc/1.0.0/) and save a numerical CSV such as [bidmc_01_Numerics.csv](https://physionet.org/files/bidmc/1.0.0/bidmc_csv/bidmc_01_Numerics.csv). Upload that single file using **Validate and upload**. The standard download archive also contains the requested files in `bidmc_csv/`. Upload each original `bidmc_XX_Numerics.csv` separately.

The importer accepts up to 256 KiB, requires the BIDMC numerical headers and compares the entire upload to the [publisher checksum manifest](https://physionet.org/files/bidmc/1.0.0/SHA256SUMS.txt) bundled with the app. Spreadsheet re-saves, edited or cropped files, archives, waveform files and fixed-attribute files fail verification. The original bytes and their SHA-256 are stored privately in SQLite, outside the static web tree. Duplicate uploads identify the existing recording. Administrators can archive recordings after stopping assigned monitors and releasing their control leases. Archive retains the evidence used by historical observations and investigations.

## Local folder import without Docker

Follow [Start locally](../README.md#start-locally) to install dependencies and set up the local database. Keep original files in separate subfolders such as:

```text
instance/dataset-inbox/
  SIM-MON-01/bidmc_01_Numerics.csv
  SIM-MON-02/bidmc_02_Numerics.csv
  SIM-MON-03/bidmc_03_Numerics.csv
```

Create the folders as needed and copy each original CSV unchanged. From the repository root, with the virtual environment active, run:

```sh
flask --app medguard datasets import-folder instance/dataset-inbox --as-admin admin
```

Use your local administrator username. This command is for a trusted local shell operator. It validates each file using the same publisher checksums as browser upload. Each recording appears separately in Import history. Folder names help you organise the files, and the monitor assignment is made explicitly in the app. The local Flask installation uses its own SQLite file unless configured otherwise.

## Assign, replay and transmit

1. Open a validated recording in **Import history**. Review the first ten usable rows. The source row number counts data rows after the header.
2. Under **Observation Data Source**, choose the virtual monitor and its existing ward. Set the starting row, optional minimum offset, speed, loop option and protocol. Optionally tick **Pick a random saved row** to choose an eligible row once when assigning the recording. The selected row is saved and reused on restart. Playback continues in source order, preserving the values from each row. Choose **Assign recording**. Assignment preserves fictional monitor and patient identifiers.
3. Open the assigned monitor and choose **Take control → Start**. **Pause** holds the current row. **Start** from pause continues toward the next row. **Restart playback** returns to the configured starting row. A non-looping run ends at **Dataset playback completed**.
4. Choose **Send once** to transmit the current source row over the configured protocol. This opens a short-lived local receiver using the same HTTP or MLLP implementation as the standing services. Scheduled playback updates the display and history. Network delivery requires **Send once**, the **Tamper simulation lab**, or an experiment.
5. To run both protocols, stop playback, release control, and assign the same recording again with the other protocol. In the tamper lab and automated experiments, select the protocol directly. A fixture only changes the transmitted copy. View the outcome in **Transmission Monitor** or **Security incidents**, then preserve the trusted evidence in a case or download the experiment report.

## Methodology and limitations

PhysioNet describes the original numerical data as sampled at 1 Hz. Header whitespace and case are normalized without modifying original bytes. Blank and `NaN` values remain missing. Only HR, PULSE, RESP and SpO₂ are used. There are no inferred blood pressure or temperature readings. Partially available rows display and transmit only present values. Unusable rows are skipped while elapsed source time is retained. Replay pacing uses observed elapsed offsets divided by the selected speed and is bounded by the local worker's polling interval. The original time offset and the new authenticated transmission time are retained separately.

The HMAC covers source checksum, row, and source offset in the FHIR extension or the HL7 `ZDS` segment. Both receivers verify the MAC first and then compare the source reference and readings with the retained row assigned to that virtual monitor. A valid sample loop creates fresh message IDs and timestamps. A malicious message can still fail at HMAC before its claimed provenance is trusted. Lab fixtures retain independent provenance for comparison.

`MEDGUARD_RESEARCH_MODE=1` is the default. It disables legacy generation and legacy acceptance. Setting `0` explicitly resumes the separate software-generated demonstration; an assigned monitor still uses its uploaded source. Older synthetic records remain stored and can be reviewed as historical records. Use the **PhysioNet Secondary Data Replay** indicator and provenance fields to distinguish published measurements from the software-generated security experiment, delivery timestamps, modifications, and outcomes. This is a research replay, with no monitoring of a real person or a live device. Review institutional ethics requirements before use and keep the local research database private.

## Citation and licence

Pimentel, M. A. F., Johnson, A. E. W., Charlton, P. H., & Clifton, D. A. (2018). *BIDMC PPG and Respiration Dataset* (version 1.0.0). PhysioNet. [10.13026/C2208R](https://doi.org/10.13026/C2208R). The publisher lists the [Open Data Commons Attribution License v1.0](https://physionet.org/files/bidmc/1.0.0/LICENSE). Follow the project page's citation guidance, including [Pimentel et al., Towards a Robust Estimation of Respiratory Rate from Pulse Oximeters](https://doi.org/10.1109/TBME.2016.2613124). No dataset measurements are distributed in this repository.
