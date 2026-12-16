# 会议整段录音处理归档

工作台自 v2.25.3 起按项目记录委员的意见和决议。这个目录不参与工作台启动、构建、侧栏打包或在线转写。保留旧实现，供日后需要离线处理整场录音时参考。

- `transcribe.py` 保留 faster-whisper 识别、术语提示、时间戳和按停顿分段的实现。
- `diarize.py` 保留 WhisperX 词级对齐、pyannote 说话人分离、按首次出现顺序分配标签和报告进度的实现。
- `test_transcribe_paragraphs.py` 只测试分段和时间戳。可在仓库根目录用 `python -m unittest discover -s archive/meeting-audio` 独立运行，无需音频、模型或密钥。

[工作台 v2.25.2 完整代码快照](https://github.com/xingtianchunyan/spark-program-workbench/tree/c679b87d89b7e86cee88d2bb0435b2f286fc5778) 保存了旧链路。查阅 Gemini 整段文件转写时，参考该版本 `spark_web/voice_provider.py` 中的 `_recording`、`spark_web/static/meeting_voice.js` 的文件上传逻辑和 `tests/test_voice_provider.py` 的协议测试。旧版服务端安装器、录音控件和全文总结入口已从运行代码中移除。

归档脚本保留原版本的依赖与接口约定。若将来复用，请独立核对模型版本及服务条款，并改用安全的凭据传递方式。不要把令牌放入命令行、日志或仓库。此目录不包含音频、会议数据、模型或密钥。
