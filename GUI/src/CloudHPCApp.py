"""cloudHPC actions of the GUI: Run on Cloud, Download results, Change API key.

The main window is Qt (PySide6), so the dialogs here are Qt as well: no
tkinter root window exists in the application. API calls go through the
cloudhpc Python SDK (pip install cloudhpc).
"""
import os
import shutil
import webbrowser
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QInputDialog, QLineEdit,
                               QMessageBox, QProgressDialog)

import cloudhpc
from cloudhpc import errors as chpc_errors
from IO_service import export_to_xml
from data_singleton import DataSingleton

APIKEY_FILE = os.path.join(Path.home(), '.cfscloudhpc', 'apikey')


def _parent():
    """Active Qt window, so the dialogs are centred on (and modal to) it."""
    return QApplication.activeWindow()


def _error(title, message):
    QMessageBox.critical(_parent(), title, message)


class _CloudHPCBase:
    """API key handling and SDK client shared by the cloudHPC actions."""

    def __init__(self):
        self.dotenv_file = APIKEY_FILE
        self.apikey = ""
        self._client = None
        self._client_key = None
        self.prepare_api_key_file()

    # ---------------------------------------------------------- key file
    def prepare_api_key_file(self):
        """Create the API-key directory and file with owner-only permissions.

        The API key grants full access to the cloudHPC account (submit jobs,
        download results, incur billing), so it must never be readable by
        other users of the machine — a real concern on shared workstations
        and HPC login nodes. os.makedirs()/open() honour the umask, which on
        the common default (022) would leave the key world-readable, hence
        the explicit chmod. On Windows POSIX modes are not enforced and
        chmod is effectively a no-op.
        """
        key_dir = os.path.dirname(self.dotenv_file)
        os.makedirs(key_dir, exist_ok=True)
        try:
            os.chmod(key_dir, 0o700)
        except OSError:
            pass

        if os.path.exists(self.dotenv_file):
            try:
                os.chmod(self.dotenv_file, 0o600)
            except OSError:
                pass
        else:
            # created directly with the right mode: no window during which
            # the file exists with permissive rights
            os.close(os.open(self.dotenv_file, os.O_CREAT | os.O_WRONLY, 0o600))

    def read_api_key(self):
        with open(self.dotenv_file, 'r') as file:
            self.apikey = file.readline().strip()
        return self.apikey

    def save_api_key(self):
        """Write the API key, keeping the file readable by its owner only."""
        fd = os.open(self.dotenv_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as file:
            file.write(self.apikey)
        try:
            os.chmod(self.dotenv_file, 0o600)   # in case it already existed
        except OSError:
            pass

    # ------------------------------------------------------------ dialogs
    def ask_api_key(self, title, label="API key:"):
        """Modal input dialog; returns the key, or None if cancelled."""
        key, ok = QInputDialog.getText(_parent(), title, label,
                                       QLineEdit.EchoMode.Normal, self.apikey)
        key = key.strip()
        return key if ok and key else None

    def ensure_valid_key(self, title):
        """Use the saved key if it works, otherwise ask until a valid key is
        entered or the user cancels. Returns True with a working key."""
        self.read_api_key()
        label = "API key:"
        while True:
            if self.apikey and self._key_ok():
                self.save_api_key()
                return True
            if self.apikey:
                label = "The API key is not valid. API key:"
            key = self.ask_api_key(title, label)
            if key is None:
                return False
            self.apikey = key

    def _key_ok(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return self.get_client().check_key()
        except chpc_errors.AuthError:
            return False
        except chpc_errors.CloudHPCError as e:   # network, rate limit, server
            _error("cloudHPC", f"Cannot check the API key:\n{e}")
            return False
        finally:
            QApplication.restoreOverrideCursor()

    def get_client(self):
        key = self.apikey.strip()
        if self._client is None or self._client_key != key:
            self._client = cloudhpc.Client(key, from_env=False, app="cloudHPC-GUI")
            self._client_key = key
        return self._client


class CloudHPCApp(_CloudHPCBase):
    """Run on Cloud (first_time=True) or Change API key (first_time=False)."""

    def __init__(self, XMLfilename, GUIsetup_filename, vCPU=None, first_time=True):
        super().__init__()
        if not first_time:
            self.change_api_key()
            return
        if not str(vCPU).isdigit():
            _error("Run on Cloud", "Select the number of vCPU first")
            return
        self.Output_filename = XMLfilename
        self.GUIsetup_filename = GUIsetup_filename
        self.cpu = int(vCPU)
        self.regular = False
        self.script = None
        self.ram = None
        self.data_instance = DataSingleton.get_instance()
        self.exported_folder_path = export_to_xml(XMLfilename)
        if self.ensure_valid_key("Run on Cloud"):
            self.read_xml_and_start_simulation()

    def change_api_key(self):
        self.read_api_key()
        key = self.ask_api_key("Change API Key", "Current API key:")
        if key is None:
            return
        self.apikey = key
        if self._key_ok():
            self.save_api_key()
            QMessageBox.information(_parent(), "Change API Key", "API key saved.")
        elif QMessageBox.question(
                _parent(), "Change API Key",
                "cloudHPC did not accept this API key. Save it anyway?") \
                == QMessageBox.StandardButton.Yes:
            self.save_api_key()

    # ------------------------------------------------------- XML settings
    def read_xml_and_start_simulation(self):
        xml_params = self.read_xml_file()
        if xml_params:
            self.script = xml_params['script']
            self.ram = xml_params['ram']
            self.regular = xml_params['regular']
            self.launch_simulation()
        else:
            _error("Run on Cloud", "The GUIsetup file has no valid <cloudExecution> section")

    def read_xml_file(self):
        try:
            root = ET.parse(self.GUIsetup_filename).getroot()
            cloud_execution = root.find('cloudExecution')
            if cloud_execution is None:
                print("cloud_execution is NONE")
                return None
            # <regular>1</regular> = regular (non-preemptible) instance, 0 = spot.
            # Older GUIsetup files use <nopre> with the same meaning.
            regular = cloud_execution.findtext('regular')
            if regular is None:
                regular = cloud_execution.findtext('nopre')
            params = {
                'script': cloud_execution.findtext('script'),
                'ram': cloud_execution.findtext('ram'),
                'regular': (regular or '0').strip() == '1',
            }
            print(f"cloudExecution {params}")
            return params
        except Exception as e:
            print(f"Error reading XML file: {e}")
        return None

    # ------------------------------------------------------------- launch
    def launch_simulation(self):
        if not self.exported_folder_path:
            _error("Execution impossible", "No folder selected")
            return

        has_files = any(
            len(v["data"].get("file", {}) or {}) > 0
            for v in self.data_instance.all_data.values())
        if not has_files:
            _error("Execution impossible", "No input file - check your data!")
            return

        print("Cloud execution starts")
        progress = QProgressDialog("Preparing the case...", None, 0, 4, _parent())
        progress.setWindowTitle("Run on Cloud")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        try:
            self._step(progress, 0, "Deleting the previous run from the storage...")
            self.delete_folder_cloudhpc()
            self._step(progress, 1, "Compressing the case...")
            self.compress_folder()
            self._step(progress, 2, "Uploading the case...")
            if self.upload_zip_file():
                self._step(progress, 3, "Launching the simulation...")
                self.execute_simulation_with_params()
        finally:
            progress.close()
            self.delete_zip_file()

    @staticmethod
    def _step(progress, value, text):
        progress.setValue(value)
        progress.setLabelText(text)
        QApplication.processEvents()

    def compress_folder(self):
        folder_path = self.exported_folder_path

        # re-generation of the folder attachments
        attachments_dir_path = os.path.join(folder_path, "attachments")
        if os.path.isdir(attachments_dir_path):
            shutil.rmtree(attachments_dir_path)
        os.makedirs(attachments_dir_path)

        # copy the files referenced in the data instance into attachments/
        for v in self.data_instance.all_data.values():
            for file_path in v["data"].get("file", None) or []:
                print(f"copied file {file_path} for simulation")
                shutil.copy(file_path, attachments_dir_path)

        # zip only the exported XML and the attachments folder
        zip_filename = os.path.join(folder_path, 'simulation.zip')
        with zipfile.ZipFile(zip_filename, 'w') as zipf:
            zipf.write(os.path.join(folder_path, self.Output_filename),
                       arcname=self.Output_filename)
            for root, dirs, files in os.walk(attachments_dir_path):
                for file in files:
                    file_path = os.path.join(root, file)
                    zipf.write(file_path, arcname=os.path.relpath(file_path, folder_path))

    def delete_folder_cloudhpc(self):
        folder = os.path.basename(self.exported_folder_path)
        try:
            print("DELETED: " + str(self.get_client().storage.delete(folder)))
        except chpc_errors.NotFoundError:
            pass  # first run: nothing to delete
        except Exception as e:
            print(f"Error during delete: {e}")

    def upload_zip_file(self):
        try:
            self.get_client().storage.upload_file(
                os.path.join(self.exported_folder_path, "simulation.zip"),
                os.path.basename(self.exported_folder_path),
                "simulation.zip",
                content_type="application/gzip")
            return True
        except ValueError as e:   # folder name cloudHPC would reject (spaces, brackets, ...)
            _error("Upload failed", str(e))
        except Exception as e:
            _error("Upload failed", f"Error during upload:\n{e}")
        return False

    def delete_zip_file(self):
        zip_path = os.path.join(self.exported_folder_path, "simulation.zip")
        if os.path.isfile(zip_path):
            os.remove(zip_path)

    def execute_simulation_with_params(self):
        client = self.get_client()
        try:
            execution_id = client.simulations.launch(
                cpu=self.cpu,
                ram=self.ram,
                script=self.script,
                folder=os.path.basename(self.exported_folder_path),
                regular=self.regular)
            print("Execution ID:", execution_id)
            webbrowser.open(client.simulation_page(execution_id))
        except Exception as e:
            _error("Run on Cloud", f"Error during simulation execution:\n{e}")


class CloudHPCDownload(_CloudHPCBase):
    """Download the result archives listed as <download> in <cloudExecution>."""

    def __init__(self, XMLfilename, GUIsetup_filename):
        super().__init__()
        self.GUIsetup_filename = GUIsetup_filename
        self.data_instance = DataSingleton.get_instance()
        self.exported_folder_path = export_to_xml(XMLfilename)
        self.download = []
        if self.ensure_valid_key("Download"):
            self.download = self.read_xml_file() or []
            self.download_compress_file()

    def read_xml_file(self):
        try:
            root = ET.parse(self.GUIsetup_filename).getroot()
            cloud_execution = root.find('cloudExecution')
            if cloud_execution is None:
                print("cloud_execution is NONE")
                return None
            return [item.text for item in cloud_execution.findall('download')]
        except Exception as e:
            print(f"Error reading XML file: {e}")
        return None

    def download_compress_file(self):
        folder_path = self.exported_folder_path
        if not folder_path:
            _error("Download failed", "No folder selected")
            return
        if not self.download:
            _error("Download failed", "No <download> files listed in the GUIsetup file")
            return

        folder = os.path.basename(folder_path)
        progress = QProgressDialog("Downloading...", "Cancel", 0, len(self.download), _parent())
        progress.setWindowTitle("Download status")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        failed = []
        for i, file_to_download in enumerate(self.download):
            if progress.wasCanceled():
                break
            progress.setValue(i)
            progress.setLabelText(f"Downloading {file_to_download}...")
            QApplication.processEvents()
            local = os.path.join(folder_path, os.pardir, file_to_download)
            try:
                print("@@ DOWNLOAD FILE " + file_to_download + " @@")
                self.get_client().storage.download(f"{folder}/{file_to_download}", local)
                shutil.unpack_archive(local, folder_path)
                print("@@ DOWNLOAD COMPLETE @@")
            except chpc_errors.NotFoundError:
                failed.append(f"{folder}/{file_to_download}: not found")
            except Exception as e:
                failed.append(f"{folder}/{file_to_download}: {e}")
            finally:
                if os.path.isfile(local):
                    os.remove(local)
        progress.setValue(len(self.download))
        progress.close()

        if failed:
            _error("Download failed", "\n".join(failed))
        # open the results folder (os.startfile exists only on Windows)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(folder_path)))
