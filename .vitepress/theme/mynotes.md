## 在windows下面安装git-crypt

![1795577685441](image/mynotes/1795577685441.png)

第一步：安装 git-crypt

Windows 下推荐通过 MSYS2 安装，它提供了现成的 git-crypt 软件包及相关依赖

```winget
winget install --id MSYS2.MSYS2 -e
```

安装之后，在 Windows 开始菜单中找到并打开 **MSYS2 MSYS** 终端

```Shell
pacman -Syu
```

如果提示关闭终端，则关闭后重新打开，再执行：

```Shell
pacman -Su
pacman -S git-crypt git gnupg
```

检查工具是否安装成功：

```Shell
git-crypt version
gpg --version
git --version
```

接下来的操作同意下 MSYS2 MSYS里面操作。

导入秘钥：

```Shell
gpg --import "path/to/your/key.asc"
```

检查私钥：

```Shell
gpg --list-secret-keys--keyid-format LONG
```

如果成功，应该能看到类似：

```Shell
sec   rsa4096/XXXXXXXXXXXXXXXX
      XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX
uid   MyNotes
ssb   rsa4096/XXXXXXXXXXXXXXXX
```

然后正常进入指定的仓库，查看仓库状态，git status，清理仓库状态，然后解密即可：

```Shell
git-crypt unlock
```

检查解密是否成功：

```Shell
git-crypt status
```


指令汇总：

现在powershell中下载MSYS2 MSYS

```Shell
winget install --id MSYS2.MSYS2 -e
```

然后在MSYS2 MSYS中

```LaTeX
# 1. 更新软件包
pacman -Syu

# 如果提示重启终端，重新打开后继续
pacman -Su

# 2. 安装所需工具
pacman -S git-crypt git gnupg

# 3. 导入原设备的 GPG 私钥
gpg --import "/d/keys/mynotes-gpg-secret.asc"

# 4. 检查私钥
gpg --list-secret-keys --keyid-format LONG

# 5. 进入本地 Git 仓库
cd /d/Git/MyNotes

# 6. 检查工作区
git status

# 7. 解锁仓库
git-crypt unlock

# 8. 检查加密状态
git-crypt status
```
