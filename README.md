# Reddit Video Maker Bot 🎥

All done WITHOUT video editing or asset compiling. Just pure ✨programming magic✨.

Created by Lewis Menelaws & [TMRRW](https://tmrrwinc.ca)

<a target="_blank" href="https://tmrrwinc.ca">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://user-images.githubusercontent.com/6053155/170528535-e274dc0b-7972-4b27-af22-637f8c370133.png">
  <source media="(prefers-color-scheme: light)" srcset="https://user-images.githubusercontent.com/6053155/170528582-cb6671e7-5a2f-4bd4-a048-0e6cfa54f0f7.png">
  <img src="https://user-images.githubusercontent.com/6053155/170528582-cb6671e7-5a2f-4bd4-a048-0e6cfa54f0f7.png" width="350">
</picture>

</a>

## Video Explainer

[![lewisthumbnail](https://user-images.githubusercontent.com/6053155/173631669-1d1b14ad-c478-4010-b57d-d79592a789f2.png)
](https://www.youtube.com/watch?v=3gjcY_00U1w)

## Motivation 🤔

These videos on TikTok, YouTube and Instagram get MILLIONS of views across all platforms and require very little effort.
The only original thing being done is the editing and gathering of all materials...

... but what if we can automate that process? 🤔

## Disclaimers 🚨

- Uploading is optional. See the publishing setup below to connect YouTube and TikTok.

## Requirements

- Python 3.10
- Playwright (this should install automatically in installation)

## Installation 👩‍💻

1. Clone this repository:
    ```sh
    git clone https://github.com/elebumm/RedditVideoMakerBot.git
    cd RedditVideoMakerBot
    ```

2. Create and activate a virtual environment:
    - On **Windows**:
        ```sh
        python -m venv ./venv
        .\venv\Scripts\activate
        ```
    - On **macOS and Linux**:
        ```sh
        python3 -m venv ./venv
        source ./venv/bin/activate
        ```

3. Install the required dependencies:
    ```sh
    pip install -r requirements.txt
    ```

4. Install Playwright and its dependencies:
    ```sh
    python -m playwright install
    python -m playwright install-deps
    ```

---

**EXPERIMENTAL!!!!**

   - On macOS and Linux (Debian, Arch, Fedora, CentOS, and based on those), you can run an installation script that will automatically install steps 1 to 3. (requires bash)
   - `bash <(curl -sL https://raw.githubusercontent.com/elebumm/RedditVideoMakerBot/master/install.sh)`
   - This can also be used to update the installation

---

5. Run the bot:
    ```sh
    python main.py
    ```

6. Visit [the Reddit Apps page](https://www.reddit.com/prefs/apps), and set up an app that is a "script". Paste any URL in the redirect URL field, for example: `https://jasoncameron.dev`.

7. The bot will prompt you to fill in your details to connect to the Reddit API and configure the bot to your liking.

8. Enjoy 😎

9. If you need to reconfigure the bot, simply open the `config.toml` file and delete the lines that need to be changed. On the next run of the bot, it will help you reconfigure those options.

(Note: If you encounter any errors installing or running the bot, try using `python3` or `pip3` instead of `python` or `pip`.)

For a more detailed guide about the bot, please refer to the [documentation](https://reddit-video-maker-bot.netlify.app/).

## Video

https://user-images.githubusercontent.com/66544866/173453972-6526e4e6-c6ef-41c5-ab40-5d275e724e7c.mp4

## Contributing & Ways to improve 📈

In its current state, this bot does exactly what it needs to do. However, improvements can always be made!

I have tried to simplify the code so anyone can read it and start contributing at any skill level. Don't be shy :) contribute!

- [ ] Creating better documentation and adding a command line interface.
- [x] Allowing the user to choose background music for their videos.
- [x] Allowing users to choose a reddit thread instead of being randomized.
- [x] Allowing users to choose a background that is picked instead of the Minecraft one.
- [x] Allowing users to choose between any subreddit.
- [x] Allowing users to change voice.
- [x] Checks if a video has already been created
- [x] Light and Dark modes
- [x] NSFW post filter

Please read our [contributing guidelines](CONTRIBUTING.md) for more detailed information.

### For any questions or support join the [Discord](https://discord.gg/qfQSx45xCV) server

## Developers and maintainers.

Elebumm (Lewis#6305) - https://github.com/elebumm (Founder)

Jason Cameron - https://github.com/JasonLovesDoggo (Maintainer)

Simon (OpenSourceSimon) - https://github.com/OpenSourceSimon

CallumIO (c.#6837) - https://github.com/CallumIO

Verq (Verq#2338) - https://github.com/CordlessCoder

LukaHietala (Pix.#0001) - https://github.com/LukaHietala

Freebiell (Freebie#3263) - https://github.com/FreebieII

Aman Raza (electro199#8130) - https://github.com/electro199

Cyteon (cyteon) - https://github.com/cyteon


## LICENSE
[Roboto Fonts](https://fonts.google.com/specimen/Roboto/about) are licensed under [Apache License V2](https://www.apache.org/licenses/LICENSE-2.0)

### Schedule reviewed videos on YouTube

Run `publish.py` on an always-on host with persistent storage for the queue and
the rendered files. Queue only videos you have reviewed and have permission to
publish. The worker accepts square or vertical MP4s up to three minutes. It
uses FFmpeg's `ffprobe` to check the file when queued and again before upload.
Install FFmpeg and confirm `ffprobe -version` works in your terminal. Each
video needs a future release time with a time-zone offset.

Enable YouTube Data API v3 in your Google Cloud project and create a Desktop app
OAuth client. On a computer with a browser, install the publishing dependencies
and authorize the channel you intend to use. Keep both JSON files outside the
repository and transfer the token securely to the host.

```sh
python -m pip install google-api-python-client google-auth-oauthlib
python publish.py authorize --client-secrets /secure/client.json --token /secure/youtube.json
```

Use five release slots per day initially. For example, use 9 a.m., noon, 3 p.m.,
6 p.m., and 9 p.m. in your audience's time zone. Replace the example timestamp with
a future slot and the applicable UTC offset.

```sh
python publish.py --db /persistent/publish.db add results/example/story.mp4 \
  --title "An example story" --made-for-kids no --publish-at 2027-01-02T09:00:00-06:00
python publish.py --db /persistent/publish.db run
python publish.py --db /persistent/publish.db list
```

The default run previews the next eligible job. After checking it, run the
following command every 15 minutes from your host's scheduler. Each invocation
uploads at most one video. YouTube stores it privately and releases it at the
queued time. Jobs become eligible two days before their release and stop being
eligible 15 minutes before release.

```sh
python publish.py --db /persistent/publish.db run --upload --token /secure/youtube.json
```

If a job stays in `uploading`, check YouTube Studio. Use
`resolve JOB_ID --video-id VIDEO_ID` to record an upload you find there. Use
`resolve JOB_ID --requeue` only after confirming YouTube has no upload for that
job. Both commands use the same `--db` option as `run`.

For CPU-only rendering, set `RVM_VIDEO_ENCODER=libx264` when running the generator.

### Automatically send five videos each day

To watch and approve the first clip before submission, follow the [human review guide](HUMAN-REVIEW.md).

Install the normal rendering dependencies, complete the Reddit configuration, and
run from the project directory on an always-on host. Clear `reddit.thread.post_id`
in `config.toml` so each scheduled render can select a new AskReddit thread.

Copy `.env.example` to `.env` and enable `YOUTUBE_UPLOAD=1` and
`TIKTOK_UPLOAD=1`. Connect your TikTok channel in Buffer, then set
`BUFFER_API_KEY`, `BUFFER_ORGANIZATION_ID`, and `BUFFER_TIKTOK_CHANNEL_ID`.
Give the key permission to read channels and posts, write posts, and upload assets.
Authorize YouTube with a Desktop OAuth client JSON and enable the YouTube Data API.

```sh
python -m pip install -r requirements-upload.txt
python youtube_upload.py authorize /secure/client.json
python autopublish.py check
python daily.py --dry-run --timezone America/Chicago
python daily.py --timezone America/Chicago
```

The scheduler defaults to 9 a.m., noon, 3 p.m., 6 p.m., and 9 p.m. in the
selected time zone. Each slot starts one render, so publishing follows rendering
and platform processing. Keep `results/` and the renderer history on persistent
storage. YouTube defaults to private. Buffer submits TikTok posts for automatic
publishing. Use `python autopublish.py list` to see provider receipts, processing
status, and jobs that need review before retrying.

To test one existing clip after connecting both accounts, run
`python autopublish.py upload /path/to/test.mp4 --wait 120`. That command sends
the clip to both destinations. For a local test with no account credentials,
run `python -m unittest discover -s tests -v` with the project dependencies and
FFmpeg installed.
