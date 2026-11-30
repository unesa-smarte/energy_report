from flask import Flask, render_template, jsonify, request
import socket
import time

app = Flask(__name__)

# Konfigurasi Gateway IoT Surabaya
GATEWAY_IP = '192.168.1.222'
GATEWAY_PORT = 8800

# Dictionary Alamat Register PZEM-016 (FC 04)
# count: jumlah register yang diminta (1 register = 16-bit / 2 Byte)
REGISTERS = {
    "voltage":   {"addr": 0x0000, "count": 1},  # 1 Reg  -> Balasan 7 Byte
    "current":   {"addr": 0x0001, "count": 2},  # 2 Regs -> Balasan 9 Byte (32-bit)
    "power":     {"addr": 0x0003, "count": 2},  # 2 Regs -> Balasan 9 Byte (32-bit)
    "energy":    {"addr": 0x0005, "count": 2},  # 2 Regs -> Balasan 9 Byte (32-bit)
    "frequency": {"addr": 0x0007, "count": 1},  # 1 Reg  -> Balasan 7 Byte
    "pf":        {"addr": 0x0008, "count": 1}   # 1 Reg  -> Balasan 7 Byte
}

# State Memori Global Sementara untuk Menampung Data Terakhir yang Sukses Dibaca
pzem_manual_state = {
    "voltage": "-", "current": "-", "power": "-", "energy": "-", "frequency": "-", "pf": "-"
}

def crc16(data: bytes) -> bytes:
    """Menghitung CRC16 Modbus RTU (Low Byte, High Byte) dengan proteksi pembatas 16-bit"""
    crc = 0xFFFF
    for pos in data:
        crc ^= pos
        for _ in range(8):
            if (crc & 1) != 0:
                crc >>= 1
                crc ^= 0xA001
            else:
                crc >>= 1
            crc &= 0xFFFF  
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


# --- 1. FUNGSI BARU: BACA DATA ECERAN PER PARAMETER (ANTI-NOISE BYTE BELAKANG) ---
def read_pzem_single_param(slave_id, param_name):
    if param_name not in REGISTERS:
        return {"status": "Error", "pesan": "Parameter tidak dikenal"}
        
    addr = REGISTERS[param_name]["addr"]
    count = REGISTERS[param_name]["count"]
    
    # Buat request frame Modbus FC 04 eceran
    pdu = bytes([slave_id, 0x04, (addr >> 8) & 0xFF, addr & 0xFF, (count >> 8) & 0xFF, count & 0xFF])
    request_frame = pdu + crc16(pdu)
    
    # Hitung ekspektasi panjang byte balasan dari PZEM:
    # Header (3 Byte: ID + FC + ByteCount) + Data (count * 2) + CRC (2 Byte)
    expected_len = 3 + (count * 2) + 2
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.5)
    
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        
        response = b""
        while len(response) < expected_len:
            chunk = s.recv(expected_len - len(response))
            if not chunk: 
                break
            response += chunk
            
        if not response:
            return {"status": "Error", "pesan": "Gateway tidak merespon"}

        # Pembersihan sampah echo gateway
        while response.endswith(b'OK') or response.endswith(b'\r') or response.endswith(b'\n'):
            if response.endswith(b'OK'): response = response[:-2]
            if response.endswith(b'\r') or response.endswith(b'\n'): response = response[:-1]

        if len(response) != expected_len:
            return {"status": "Error", "pesan": f"Paket tidak standar ({len(response)} Byte)"}
            
        # Validasi CRC Paket Pendek
        if crc16(response[:-2]) != response[-2:]:
            print(f"[ECERAN WARNING] ID {slave_id} [{param_name}] -> CRC Missmatch!")
            return {"status": "Warning", "pesan": "CRC Mismatch (Kabel Noise)"}
            
        # Validasi Silang ID (Anti-Data Siluman Tertukar di Buffer)
        if response[0] != slave_id:
            return {"status": "Error", "pesan": "ID Salah Alamat"}

        # Jika Lolos Semua Proteksi -> Ambil Sisi Byte Datanya Saja
        data_bytes = response[3:-2]
        
        # Ekstraksi Nilai Konversi Murni
        if param_name == "voltage":
            val = int.from_bytes(data_bytes, byteorder='big') * 0.1
            return {"status": "Success", "value": round(val, 1)}
            
        elif param_name == "current":
            # Word-Swapped 32-bit Data (Low Register dahulu baru High Register)
            low_word = int.from_bytes(data_bytes[0:2], byteorder='big')
            high_word = int.from_bytes(data_bytes[2:4], byteorder='big')
            val = ((high_word << 16) | low_word) * 0.001
            return {"status": "Success", "value": round(val, 3)}
            
        elif param_name == "power":
            low_word = int.from_bytes(data_bytes[0:2], byteorder='big')
            high_word = int.from_bytes(data_bytes[2:4], byteorder='big')
            val = ((high_word << 16) | low_word) * 0.1
            return {"status": "Success", "value": round(val, 1)}
            
        elif param_name == "energy":
            low_word = int.from_bytes(data_bytes[0:2], byteorder='big')
            high_word = int.from_bytes(data_bytes[2:4], byteorder='big')
            val = (high_word << 16) | low_word
            return {"status": "Success", "value": val}
            
        elif param_name == "frequency":
            val = int.from_bytes(data_bytes, byteorder='big') * 0.1
            return {"status": "Success", "value": round(val, 1)}
            
        elif param_name == "pf":
            val = int.from_bytes(data_bytes, byteorder='big') * 0.01
            return {"status": "Success", "value": round(val, 2)}
            
    except Exception as e:
        return {"status": "Error", "pesan": str(e)}
    finally:
        s.close()


# --- 2. FUNGSI SCAN ID (Tembak F8 03 00 02 00 01) ---
def scan_pzem_id_raw():
    pdu = bytes([0xF8, 0x03, 0x00, 0x02, 0x00, 0x01])
    request_frame = pdu + crc16(pdu)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = b""
        while len(response) < 7:
            chunk = s.recv(7 - len(response))
            if not chunk: break
            response += chunk
        if len(response) < 5: return None
        actual_id = response[4]
        calculated_crc = crc16(response[:-2])
        if calculated_crc[0] != response[-2] or calculated_crc[1] != response[-1]:
            print(f"[SCAN WARNING] CRC balasan tidak cocok untuk ID: {actual_id}")
            return actual_id
        return actual_id
    except Exception as e:
        print(f"Scan Socket Error: {e}")
        return None
    finally:
        s.close()

# --- 3. FUNGSI UBAH SLAVE ID (FC 06 ke Register 0x0002) ---
def change_slave_id_raw(current_id, new_id):
    if not (1 <= new_id <= 247): return False, "ID baru harus di antara 1 - 247"
    pdu = bytes([current_id, 0x06, 0x00, 0x02, 0x00, new_id])
    request_frame = pdu + crc16(pdu)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = s.recv(8)
        if len(response) == 8 and response[1] == 0x06:
            return True, f"Sukses! ID diubah menjadi {new_id}"
        return False, "Gagal mengubah ID."
    except Exception as e: return False, str(e)
    finally: s.close()

# --- 4. FUNGSI RESET ENERGY (FC 0x42) ---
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


# --- ROUTE FLASK WEB ---
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/read/<int:slave_id>')
def api_read(slave_id):
    """
    KOREKSI TOTAL: Route ini memanggil pembacaan parameter secara estafet berkelanjutan.
    Setiap parameter diberikan jeda tidur singkat (10-20ms) di sisi Python agar 
    jalur RS485 rileks sebelum dikembalikan utuh ke JavaScript format lama.
    """
    global pzem_manual_state
    params = ["voltage", "current", "power", "energy", "frequency", "pf"]
    any_success = False
    pesan_error_kabel = ""

    for item in params:
        result = read_pzem_single_param(slave_id, item)
        
        if result and result["status"] == "Success":
            pzem_manual_state[item] = result["value"]
            any_success = True
        else:
            # Jika noise, data lama di memori tetap dipertahankan agar bar tidak anjlok ke 0, 
            # tetapi status dicatat
            pesan_error_kabel = result.get("pesan", "Noise")
        
        # Amankan bus RS485 dari hentakan data berlebih
        time.sleep(0.02)

    if any_success:
        # Kembalikan data dengan struktur dictionary lama agar index.html tidak error membaca
        payload = {
            "slave_id": slave_id,
            "status": "Success" if not pesan_error_kabel else "Warning",
            "pesan": pesan_error_kabel,
            "voltage": pzem_manual_state["voltage"],
            "current": pzem_manual_state["current"],
            "power": pzem_manual_state["power"],
            "energy": pzem_manual_state["energy"],
            "frequency": pzem_manual_state["frequency"],
            "pf": pzem_manual_state["pf"]
        }
        print(f"[REKAP ECERAN] ID {slave_id} -> V: {payload['voltage']} | A: {payload['current']} | Status: {payload['status']}")
        return jsonify({"status": "success", "data": payload})
    
    return jsonify({"status": "error", "message": f"Gagal membaca data dari Slave ID {slave_id}. Respon: {pesan_error_kabel}"}), 500


@app.route('/api/scan_id', methods=['GET'])
def api_scan_id():
    detected_id = scan_pzem_id_raw()
    if detected_id is not None:
        return jsonify({"status": "success", "detected_id": detected_id})
    return jsonify({"status": "error", "message": "PZEM tidak merespon scan"}), 500

@app.route('/api/change_id', methods=['POST'])
def api_change_id():
    try:
        req = request.get_json()
        success, msg = change_slave_id_raw(int(req['current_id']), int(req['new_id']))
        return jsonify({"status": "success" if success else "error", "message": msg})
    except Exception as e: return jsonify({"status": "error", "message": str(e)}), 400

@app.route('/api/reset_energy/<int:slave_id>', methods=['POST'])
def api_reset_energy(slave_id):
    success, msg = reset_energy_raw(slave_id)
    return jsonify({"status": "success" if success else "error", "message": msg})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)