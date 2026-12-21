[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)

![image](https://img.shields.io/badge/dynamic/json?color=41BDF5&logo=home-assistant&label=integration%20usage&suffix=%20installs&cacheSeconds=15600&url=https://analytics.home-assistant.io/custom_integrations.json&query=$.innova.total)


# homeassistant-innova

Custom Component for controlling some Innova Heat and A/C products through [Home Assistant](https://www.home-assistant.io/) ([2.0](https://www.innovaenergie.com/prodotti/climatizzatore-senza-unita-esterna/2.0-verticale/) and [AirLeaf](https://www.innovaenergie.com/prodotti/fancoils/airleaf/) currently supported)

## Verified local control

The manifest and test requirements use the archive of the
[`reliable-local-control` branch](https://github.com/andreacasarin/innova-controls/tree/reliable-local-control)
of the client fork. Pushing a client fix to that branch makes it available
for the next fresh install without editing the integration. Installing or
refreshing the client requires network access. Device control stays local.

Each entry serializes polling and actions. Failed routine polls retry after
5, 15 and 45 seconds plus jitter. After all four attempts fail, Home Assistant
schedules single recovery reads after 30, 60 and 120 seconds, then returns to
the configured interval. Shorter configured intervals always take precedence.
The same recovery schedule applies if command verification exhausts its
attempts or times out after starting I/O without any fresh reading. Recovery
only reads status. A confirmed reading restores normal polling. Setup keeps
Home Assistant's usual schedule. Commands use a fresh reading for verification. A
retry reads again before sending and only repeats a confirmed mismatch.
A newer request for the same setting supersedes pending retries. The overall
action deadline is 150 seconds.

### Troubleshooting

To capture transient failures, enable debug logging on the Innova integration
page in Home Assistant before reproducing the issue. When a retry succeeds,
the coordinator reports the attempt number at debug level. Disable debug
logging to download the log. Review it for private information before sharing.
The integration keeps no separate log or persistent retry counters.

### Development tests

Use Python 3.14 in an isolated environment. The tests simulate HTTP responses
and exercise the installed client without contacting hardware.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

To test a new client commit in an existing virtual environment, refresh
the branch archive even if the package version has stayed the same.

```sh
python -m uv pip install --reinstall-package innova-controls -r requirements.txt
python -m unittest discover -s tests -v
```

Home Assistant uses the version in the URL fragment to recognize an installed
client offline. Restarting Home Assistant does not fetch every branch change.
When changing the client package version, update the fragment in both files.
For a stable release, use a published version or an immutable revision.

## Installation

### HACS

The Innova integration is available through [HACS](https://hacs.xyz/).

[Download](https://hacs.xyz/docs/setup/prerequisites) and [configure](https://hacs.xyz/docs/configuration/basic) HACS. 

https://peyanski.com/how-to-install-home-assistant-community-store-hacs/

Once installed and configured, you can search for the Innova in HACS' integration section.

From there, jump to the [configuration](#configuration) of this readme to continue setup your Innova device.

### Manual Installation

You can also manually install as a custom component on your Home Assistant installation.

Copy the entire [custom_components/innova](custom_components/innova) directory
into the `custom_components` directory in your Home Assistant configuration.
Restart Home Assistant before adding the integration.

### Configuration

#### From UI
This integration can be configured from the HA UI. You may need a hard refresh in your browser if you just installed the component.

##### Go to Settings -> Devices & Services

<img src="https://user-images.githubusercontent.com/2893453/169904177-26647057-da76-4aea-b69b-54ffc736fe0c.png" width="400"/>

##### Then Add Integrations
<img src="https://user-images.githubusercontent.com/2893453/169904299-b64b0d2b-889c-4efe-b9de-46f64d0fe210.png" width="300"/>

##### Search for Innova
![image](https://user-images.githubusercontent.com/2893453/169904659-202e9d07-19ca-4b98-a30c-d83678394221.png)

##### Configure the IP Address and optionally the area 
![image](https://user-images.githubusercontent.com/2893453/169904756-59319900-ce0c-41ec-8fdd-66861758b090.png)
![image](https://user-images.githubusercontent.com/2893453/169904861-43500d8f-3365-459c-b9e7-f3fd7efe5bd9.png)
##### That's it, you now have an Innova device and entity configured
![image](https://user-images.githubusercontent.com/2893453/169904968-11df645f-d3c1-4000-9219-6fd9ac8d68e8.png)

<img src="https://user-images.githubusercontent.com/2893453/169905005-c2ada883-ca09-440e-9cc4-7e5a9630cb64.png" width="500"/>

##### Repeat the process for multiple units

##### Restart Home Assistant


At this point you should have a new device with a climate entity that can control the Innova unit and a sensor entity for the current ambient temperature.
