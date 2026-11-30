from flask import Flask, render_template, jsonify
from datetime import datetime
import socket
import time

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
# FUNGSI UTAMA PENGUKURAN 23 BYTE YANG TADI (Taruh di sini)
# =================================================================
def read_pzem_raw(slave_id=1):
    pdu = bytes([slave_id, 0x04, 0x00, 0x00, 0x00, 0x09])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    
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
            return {"slave_id": slave_id, "status": "Error Total", "pesan": "Gateway tidak merespon"}

        while response.endswith(b'OK') or response.endswith(b'\r') or response.endswith(b'\n'):
            if response.endswith(b'OK'): response = response[:-2]
            if response.endswith(b'\r') or response.endswith(b'\n'): response = response[:-1]

        if len(response) != 23:
            status_pembacaan = "Warning"
            pesan_error = f"Paket tidak standar ({len(response)} Byte)"
            if len(response) < 5: 
                return {"slave_id": slave_id, "status": "Error", "pesan": pesan_error}
            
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
        return {"slave_id": slave_id, "status": "Error Crash", "pesan": str(e)}
    finally:
        s.close()


# =================================================================
# STATE MANAGEMENT & FLASK ROUTING BELOW
# =================================================================
pzem_states = {}
for i in range(1, 31):
    pzem_states[i] = {
        "voltage": "-", "current": "-", "power": "-", 
        "energy": "-", "frequency": "-", "pf": "-",
        "last_success_time": None, "status": "Offline"
    }

@app.route('/')
def dashboard():
    return render_template('dashboard.html')

@app.route('/api/pzem/<int:slave_id>')
def api_get_pzem(slave_id):
    # Ambil data mentah dari kabel via gateway
    data_sensor = read_pzem_raw(slave_id)
    
    current_time = time.time()
    
    if data_sensor and data_sensor.get("status") in ["Success", "Warning"]:
        
        # =================================================================
        # GERBANG VALIDASI SILANG: ANTI-DATA PHANTOM / TERTUKAR
        # =================================================================
        # Cek apakah ID di biner balasan SAMA dengan ID yang sedang kita minta
        if data_sensor.get("slave_id") != slave_id:
            print(f"[MUTING PHANTOM] Ditolak! Meminta ID {slave_id} tapi buffer berisi data ID {data_sensor.get('slave_id')}")
            
            # Jangan update data, set status menjadi error/offline karena sensor aslinya tidak merespon
            pzem_states[slave_id]["status"] = "Error"
            
        else:
            # Jika ID sinkron dan cocok, baru data resmi dimasukkan ke row dashboard
            pzem_states[slave_id].update({
                "voltage": data_sensor["voltage"],
                "current": data_sensor["current"],
                "power": data_sensor["power"],
                "energy": data_sensor["energy"],
                "frequency": data_sensor["frequency"],
                "pf": data_sensor["pf"],
                "last_success_time": current_time if data_sensor["voltage"] != "-" else pzem_states[slave_id]["last_success_time"],
                "status": data_sensor["status"]
            })
    else:
        pzem_states[slave_id]["status"] = "Error"

    last_success = pzem_states[slave_id]["last_success_time"]
    time_ago = round(current_time - last_success, 1) if last_success else "Tidak pernah"

    return jsonify({
        "slave_id": slave_id,
        "data": pzem_states[slave_id],
        "time_ago": time_ago
    })

@app.route('/pzem/<int:slave_id>')
def single_pzem(slave_id):
    # Mengarah ke file index.html yang sudah diperbarui di atas
    return render_template('single.html')
 
 # ---  FUNGSI RESET ENERGY (FC 0x42) ---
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
    app.run(host='0.0.0.0', port=5000, debug=True)