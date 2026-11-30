# PDF 中文字体

字体：Noto Sans SC，常规字重 400。项目只嵌入当前 PDF 使用的字形。

- 官方来源：https://github.com/google/fonts/blob/2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf
- 源文件 Git blob SHA1：`fb0637bafbcd804fe32152370a1225990745b4bc`
- 源文件 SHA256：`a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da`
- 分发静态 TTF SHA256：`643fc194367cb2b7799a8d953314e9c99b3a632f43be9b8516c4d792d31fa133`
- 许可证：同目录 `OFL.txt`，SIL Open Font License 1.1；保留官方版权信息。
- 转换工具：fontTools 4.66.1。构建时执行 `fonttools varLib.instancer input.ttf wght=400 --update-name-table -o NotoSansSC-Regular.ttf`；运行时不依赖 fontTools、不联网获取字体。

静态字体由官方可变字体生成，未删减字符集合。不得用服务器私有商业字体替换后随软件分发。
