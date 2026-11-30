from flask import Flask, render_template, jsonify
from datetime import datetime
import socket
import time
import threading
import os

app = Flask(__name__)

# KIPAS KONFIGURASI GATEWAY ANDA
GATEWAY_IP = "192.168.1.222"  # Sesuaikan dengan IP Gateway Anda
GATEWAY_PORT = 8800           # Sesuaikan dengan Port Gateway Anda

# =================================================================
# FUNGSI BANTUAN: HITUNG CRC-16 MODBUS
# =================================================================
def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for pos in data:
        crc ^= pos
        for _ in range(8):
            if (crc & 1) != 0:
                crc >>= 1
                crc ^= 0xA001
            else:
                crc >>= 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


# =================================================================
# FUNGSI UTAMA PENGUKURAN 23 BYTE (MURNI DARI SCRIPT PATOKAN ANDA)
# =================================================================
def read_pzem_raw(slave_id=1):
    pdu = bytes([slave_id, 0x04, 0x00, 0x00, 0x00, 0x09])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.8) # Diperpendek sedikit agar sirkulasi background thread lancar
    
    status_pembacaan = "Success"
    pesan_error = ""
    
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        
        response = b""
        while len(response) < 23:
            chunk = s.recv(23 - len(response))
            if not chunk:
                break
            response += chunk
            
        if not response:
            return {"slave_id": slave_id, "status": "Offline", "pesan": "Gateway tidak merespon"}

        while response.endswith(b'OK') or response.endswith(b'\r') or response.endswith(b'\n'):
            if response.endswith(b'OK'): response = response[:-2]
            if response.endswith(b'\r') or response.endswith(b'\n'): response = response[:-1]

        if len(response) != 23:
            status_pembacaan = "Warning"
            pesan_error = f"Paket tidak standar ({len(response)} Byte)"
            if len(response) < 5: 
                return {"slave_id": slave_id, "status": "Offline", "pesan": pesan_error}
            
        calculated_crc = crc16(response[:-2]) 
        int_crc_hitung_low  = calculated_crc[0]
        int_crc_hitung_high = calculated_crc[1]
        int_crc_kabel_low   = response[-2] if len(response) >= 22 else 0
        int_crc_kabel_high  = response[-1] if len(response) >= 23 else 0
        
        if int_crc_hitung_low != int_crc_kabel_low or int_crc_hitung_high != int_crc_kabel_high:
            status_pembacaan = "Warning"
            pesan_error = "CRC Mismatch (Kabel Noise)"
            print(f"[CONSOLE WARNING] ID {slave_id} -> CRC Kabel: {response[-2:].hex().upper()} | Hitung: {calculated_crc.hex().upper()}")

        # PARSING DATA DENGAN SENSOR PROTEKSI (JIKA UNDEFINED -> "-")
        try:
            voltage = int.from_bytes(response[3:5], byteorder='big') * 0.1
            voltage = round(voltage, 1)
        except: voltage = "-"

        try:
            current_low = int.from_bytes(response[5:7], byteorder='big')
            current_high = int.from_bytes(response[7:9], byteorder='big')
            current = ((current_high << 16) | current_low) * 0.001
            current = round(current, 3)
        except: current = "-"

        try:
            power_low = int.from_bytes(response[9:11], byteorder='big')
            power_high = int.from_bytes(response[11:13], byteorder='big')
            power = ((power_high << 16) | power_low) * 0.1
            power = round(power, 1)
        except: power = "-"

        try:
            energy_low = int.from_bytes(response[13:15], byteorder='big')
            energy_high = int.from_bytes(response[15:17], byteorder='big')
            energy = (energy_high << 16) | energy_low
        except: energy = "-"

        try:
            frequency = int.from_bytes(response[17:19], byteorder='big') * 0.1
            frequency = round(frequency, 1)
        except: frequency = "-"

        try:
            pf = int.from_bytes(response[19:21], byteorder='big') * 0.01
            pf = round(pf, 2)
        except: pf = "-"

        return {
            "slave_id": response[0] if len(response) > 0 else slave_id,
            "status": status_pembacaan,
            "pesan": pesan_error,
            "voltage": voltage,
            "current": current,
            "power": power,
            "energy": energy,
            "frequency": frequency,
            "pf": pf
        }
        
    except Exception as e:
        print(f"[CRASH] ID {slave_id}: {e}")
        return {"slave_id": slave_id, "status": "Offline", "pesan": str(e)}
    finally:
        s.close()


# =================================================================
# GLOBAL STATE MEMORI RAM (Murni Mengikuti ID 1 s.d 30)
# =================================================================
pzem_states = {}
for i in range(1, 31):
    pzem_states[i] = {
        "voltage": "-", "current": "-", "power": "-", 
        "energy": "-", "frequency": "-", "pf": "-",
        "last_success_time": None, "status": "Offline", "pesan": ""
    }


# =================================================================
# LOGGER: AUTO-ROTATE FILE TEXT PER JAM (MURNI TANPA MAPPING)
# =================================================================
def write_dynamic_hourly_log(slave_id, log_data, status_string):
    waktu_obj = datetime.now()
    stamp_file = waktu_obj.strftime("%Y%m%d_%H") 
    filename = f"log_{stamp_file}.txt"
    waktu_baris = waktu_obj.strftime("%Y-%m-%d %H:%M:%S")
    
    if not os.path.exists(filename):
        try:
            with open(filename, "a") as f:
                f.write("WAKTU_LOG,ID,VOLT(V),ARUS(A),DAYA(W),ENERGI(Wh),FREQ(Hz),PF,STATUS\n")
        except Exception as e:
            print(f"[LOGGER ERROR] Gagal membuat file log baru: {e}")
            
    try:
        with open(filename, "a") as f:
            # Ditulis murni apa adanya sesuai slave_id yang diproses
            baris_log = f"{waktu_baris},{slave_id},{log_data['voltage']},{log_data['current']},{log_data['power']},{log_data['energy']},{log_data['frequency']},{log_data['pf']},{status_string}\n"
            f.write(baris_log)
    except Exception as e:
        print(f"[LOGGER ERROR] Gagal menulis ke file {filename}: {e}")


# =================================================================
# FUNGSI DARURAT: PANCINGAN REALTERM (DIJALANKAN SEKALI SAAT MACET)
# =================================================================
def trigger_realterm_flush():
    print("\n[ EMERGENCY FLASH] Menjalankan fungsi pancingan RealTerm otomatis...")
    try:
        # Buka koneksi TCP baru untuk menggetok Gateway
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        
        # Paksa ke mode non-blocking untuk menguras buffer
        s.setblocking(False)
        time.sleep(0.3) # Jeda singkat memberi waktu Gateway memuntahkan data
        
        try:
            sampah = s.recv(2048)
            if sampah:
                print(f"    -> Sukses menguras {len(sampah)} Byte data hantu dari Gateway!")
        except BlockingIOError:
            pass
            
        # Tutup koneksi kasar untuk me-reset sesi di Gateway
        s.setblocking(True)
        s.close()
        print("[ EMERGENCY FLASH] Selesai! Sesi Gateway kembali steril.\n")
    except Exception as e:
        print(f"[ EMERGENCY FLASH ERROR] Gagal menguras gateway: {e}")


# =================================================================
# ENGINE LATAR BELAKANG: POLLING LOOP MURNI ID 1 - 30
# =================================================================
# =================================================================
# ENGINE LATAR BELAKANG: RETRY DI TEMPAT JIKA TERJADI PERGESERAN ID
# =================================================================
def background_hardware_loop():
    target_ids = list(range(1, 31))
    
    print("[SYSTEM] Engine Latar Belakang RS485 Anti-Pergeseran (Retry di Tempat) Aktif...")
    
    shift_terus = 0
    
    while True:
        for slave_id in target_ids:
            
            # Kita gunakan loop internal untuk mendesak ID yang sama jika terjadi pergeseran
            while True:
                data_sensor = read_pzem_raw(slave_id)
                
                current_row_log = {"voltage": 0, "current": 0, "power": 0, "energy": 0, "frequency": 0, "pf": 0}
                status_log = "Offline"
                
                if data_sensor and data_sensor.get("status") in ["Success", "Warning"]:
                    
                    # ---------------------------------------------------------
                    # FILTER PERGESERAN: JIKA DATA YANG DITERIMA BUKAN ID SEHARUSNYA
                    # ---------------------------------------------------------
                    if data_sensor.get("slave_id") != slave_id:
                        shift_terus +=1
                        print(f"[SHIFT DETECTED] Meminta ID {slave_id} tapi kabel merespon ID {data_sensor.get('slave_id')}.")
                        print(f"[RETRY] ..meminta ulang ID {slave_id}, shift ke-{shift_terus}")
                        
                        # Diam sejenak memberi napas agar biner hantu/sisa berlalu dari kabel
                        time.sleep(0.5) 
                        
                        # KONTROL LOGIKA: 'continue' akan membuat Python mengulang baris 'read_pzem_raw(slave_id)' 
                        # dengan nomor ID yang SAMA, tanpa maju ke ID berikutnya.
                        
                        continue 
                        
                    else:
                        # DATA VALID (SINKRON): Masukkan ke RAM Dashboard
                        pzem_states[slave_id].update({
                            "voltage": data_sensor["voltage"],
                            "current": data_sensor["current"],
                            "power": data_sensor["power"],
                            "energy": data_sensor["energy"],
                            "frequency": data_sensor["frequency"],
                            "pf": data_sensor["pf"],
                            "last_success_time": time.time() if data_sensor["voltage"] != "-" else pzem_states[slave_id]["last_success_time"],
                            "status": data_sensor["status"],
                            "pesan": "Lancar"
                        })
                        
                        for k in current_row_log.keys():
                            current_row_log[k] = data_sensor[k] if data_sensor[k] != "-" else 0
                        status_log = data_sensor["status"]
                
                    if shift_terus >=5:
                        shift_terus=0
                        trigger_realterm_flush()
                
                
                else:
                    # JIKA MODUL OFFLINE / TIMEOUT
                    pzem_states[slave_id]["status"] = "Offline"
                    pzem_states[slave_id]["pesan"] = data_sensor.get("pesan", "Mati Total")
                    status_log = "Offline"

                # EKSEKUSI TULIS FILE TEKS REAL-TIME
                write_dynamic_hourly_log(slave_id, current_row_log, status_log)
                
                # BREAK keluar dari loop internal 'while True' karena data ID ini sudah beres (sukses/offline murni)
                # Sehingga loop FOR bisa lanjut melangkah ke ID berikutnya.
                break 
                
            # Jeda normal antar-modul setelah ID saat ini dinyatakan clear
            time.sleep(1)

# Jalankan Background Engine sebelum Flask start
bg_thread = threading.Thread(target=background_hardware_loop, daemon=True)
bg_thread.start()


# =================================================================
# FLASK INTERFACE ROUTING MURNI (FETCH VIA RAM)
# =================================================================
@app.route('/')
def dashboard():
    return render_template('dashboard1.html')

@app.route('/api/pzem/<int:slave_id>')
def api_get_pzem(slave_id):
    """
    Membaca data murni dari RAM global berdasarkan slave_id tanpa mapping
    """
    # Proteksi jika ada request di luar range array 1-30
    if slave_id not in pzem_states:
        return jsonify({"error": "ID di luar jangkauan panel"}), 400
        
    current_time = time.time()
    last_success = pzem_states[slave_id]["last_success_time"]
    time_ago = round(current_time - last_success, 1) if last_success else "Tidak pernah"

    return jsonify({
        "slave_id": slave_id,
        "data": pzem_states[slave_id],
        "time_ago": time_ago
    })

@app.route('/pzem/<int:slave_id>')
def single_pzem(slave_id):
    return render_template('single.html')
 
# --- FUNGSI RESET ENERGY MURNI (FC 0x42) ---
def reset_energy_raw(slave_id):
    pdu = bytes([slave_id, 0x42])
    request_frame = pdu + crc16(pdu)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = s.recv(4)
        if len(response) == 4 and response[1] == 0x42:
            return True, "Energi (Wh) berhasil di-reset!"
        return False, "Gagal mereset energi."
    except Exception as e: return False, str(e)
    finally: s.close()
 
@app.route('/api/reset_energy/<int:slave_id>', methods=['POST'])
def api_reset_energy(slave_id):
    success, msg = reset_energy_raw(slave_id)
    return jsonify({"status": "success" if success else "error", "message": msg})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)