# Review the first video

A draft stays on this computer until you release it. You can review an existing MP4 before connecting any accounts. Run these commands from the directory containing `review.py`.

```sh
python -m pip install -r requirements-upload.txt
python review.py draft my-video.mp4 --source first-video --title "My first video"
python review.py preview first-video --out first-video.html
```

Open `first-video.html` in your browser. Play the video with sound. Check the words against the source, the on-screen credits and the outgoing YouTube and TikTok captions. The MP4 and page can be viewed offline together. The page shows a snapshot of the queue at the time it was generated.

| What you want to do | Command |
| --- | --- |
| Find a scheduled clip waiting for you | `python review.py list` |
| Change its outgoing title | `python review.py edit first-video --title "Revised title"` |
| Change one platform's description | `python review.py --to youtube edit first-video --description "Credit and source link"` |
| Keep it out of the publishing queue | `python review.py decline first-video` |
| Release both deliveries to the queue | `python review.py approve first-video` |
| Approve and send this video now | `python review.py approve first-video --send-now` |
| See a separate receipt and status for each platform | `python autopublish.py list` |

The approval command contacts each provider, displays the connected account, channel ID, outgoing text, YouTube visibility and file fingerprint. Type `approve` in the terminal only after you recognize the destinations. TikTok audience settings are managed in TikTok and Buffer. Reopen the preview after an edit. The worker checks the file and account again before sending. A changed destination returns that delivery to your review queue.

Use an existing TikTok account or create one. In [Buffer Channels](https://publish.buffer.com/settings/channels), add TikTok, sign in on TikTok and authorize the connection. Choose automatic publishing for that channel. In Google, authorize the YouTube **channel** you want using `python youtube_upload.py authorize /path/to/client.json`. Store the Buffer API settings and YouTube token on the computer that runs the bot. Keep passwords, tokens and verification codes out of Git and chat. [Buffer's TikTok guide](https://support.buffer.com/en-us/articles/using-tiktok-with-buffer-oGEroY9Of2)

Set `PUBLISH_REVIEW=1` in `.env` to hold newly scheduled clips. After the first real post has been verified on both services, you can choose unattended publishing with `PUBLISH_REVIEW=0`. Changing the setting affects future clips. Existing holds still require your decision. YouTube starts with private visibility. Set `YOUTUBE_PRIVACY=public` if you want public uploads and your YouTube API project permits them.

A local status of `held` means a person must review the clip. A status of `review` means the remote service may already have received an attempted post. Check the native account before using `autopublish.py resolve` or `retry`. A provider receipt and its reported audience are the evidence for a live post.

