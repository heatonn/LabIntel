import paramiko

hostname = "192.168.2.46"
port = 22
username = "admin"
key_file = "key.key"

remote_file_path = "/mnt/SSDPool/jellyfinDataset/config/data/jellyfin.db*"
local_file_path = "jellyfin.db*"


ssh.connect()


def downloadFile():
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(hostname, port, username, key_file)
        sftp = ssh.open_sftp()
        print(f"Downloading {remote_file_path}")
        sftp.get(remote_file_path, local_file_path)
        print("Download Complete!   ")
        sftp.close()
    except Exception as e:
        print(f"Error: {e}")
    finally:
        ssh.close()


if __name__ == "__main__":
    downloadFile()
