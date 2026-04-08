# launchd セットアップ

```bash
# 1. plist を LaunchAgents にコピー
cp scripts/launchd/com.nenshu.fetch.plist ~/Library/LaunchAgents/

# 2. ロード
launchctl bootstrap gui/$UID ~/Library/LaunchAgents/com.nenshu.fetch.plist

# 3. 状態確認
launchctl list | grep nenshu
launchctl print gui/$UID/com.nenshu.fetch

# 4. 即時実行 (動作確認)
launchctl kickstart -k gui/$UID/com.nenshu.fetch

# 5. 解除
launchctl bootout gui/$UID ~/Library/LaunchAgents/com.nenshu.fetch.plist
```

ログ:
- `data/logs/launchd.out.log`
- `data/logs/launchd.err.log`
- `data/logs/nenshu.log` (アプリ内部ログ)
