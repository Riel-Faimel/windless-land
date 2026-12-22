// Native hot paths for Windless Land.
//
// This file deliberately owns only two pure, deterministic kernels:
//   * TerrainField: elevation / slope from the existing root plate field;
//   * life_pass: pass one of EcologyManager._simulate_life (metabolism,
//     feeding, predation, ageing and starvation).
//
// All mutable game state stays in Python.  The kernels receive immutable
// inputs, do arithmetic in the same order as the Python implementation, and
// return explicit updates for Python to apply.  No game objects or save state
// are cached here.

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

namespace py = pybind11;

namespace {

constexpr uint64_t kMask64 = ~uint64_t{0};
constexpr double kUnit53 = 1.0 / 9007199254740992.0;  // 1 / 2**53

inline uint64_t mix64(uint64_t value) {
    value ^= value >> 30;
    value *= 0xBF58476D1CE4E5B9ULL;
    value ^= value >> 27;
    value *= 0x94D049BB133111EBULL;
    value ^= value >> 31;
    return value;
}

inline double unit_from_seed(uint64_t seed) {
    return static_cast<double>(mix64(seed) >> 11) * kUnit53;
}

// ---------------------------------------------------------------- BLAKE2b-512/64
// Python's seed_value() is hashlib.blake2b(text.encode("utf-8"),
// digest_size=8), little-endian.  This is the standard BLAKE2b compression
// function with the digest length parameter and a 64-bit tree counter.

constexpr std::array<uint64_t, 8> kB2Iv = {
    0x6A09E667F3BCC908ULL, 0xBB67AE8584CAA73BULL,
    0x3C6EF372FE94F82BULL, 0xA54FF53A5F1D36F1ULL,
    0x510E527FADE682D1ULL, 0x9B05688C2B3E6C1FULL,
    0x1F83D9ABFB41BD6BULL, 0x5BE0CD19137E2179ULL,
};

constexpr uint8_t kB2Sigma[10][16] = {
    {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15},
    {14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3},
    {11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4},
    {7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8},
    {9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13},
    {2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9},
    {12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11},
    {13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10},
    {6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5},
    {10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0},
};

inline uint64_t rotr64(uint64_t value, int shift) {
    return (value >> shift) | (value << (64 - shift));
}

inline void blake2b_g(std::array<uint64_t, 16>& v, int a, int b, int c, int d,
                      uint64_t x, uint64_t y) {
    v[a] = v[a] + v[b] + x;
    v[d] = rotr64(v[d] ^ v[a], 32);
    v[c] = v[c] + v[d];
    v[b] = rotr64(v[b] ^ v[c], 24);
    v[a] = v[a] + v[b] + y;
    v[d] = rotr64(v[d] ^ v[a], 16);
    v[c] = v[c] + v[d];
    v[b] = rotr64(v[b] ^ v[c], 63);
}

void blake2b_compress(std::array<uint64_t, 8>& h, const uint8_t block[128],
                      uint64_t counter, bool last) {
    std::array<uint64_t, 16> m{};
    for (int i = 0; i < 16; ++i) {
        uint64_t word = 0;
        for (int j = 0; j < 8; ++j) {
            word |= static_cast<uint64_t>(block[i * 8 + j]) << (8 * j);
        }
        m[i] = word;
    }
    std::array<uint64_t, 16> v{};
    for (int i = 0; i < 8; ++i) {
        v[i] = h[i];
        v[i + 8] = kB2Iv[i];
    }
    v[12] ^= counter;
    if (last) {
        v[14] ^= kMask64;
    }
    for (int round = 0; round < 12; ++round) {
        const uint8_t* s = kB2Sigma[round % 10];
        blake2b_g(v, 0, 4, 8, 12, m[s[0]], m[s[1]]);
        blake2b_g(v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
        blake2b_g(v, 2, 6, 10, 14, m[s[4]], m[s[5]]);
        blake2b_g(v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
        blake2b_g(v, 0, 5, 10, 15, m[s[8]], m[s[9]]);
        blake2b_g(v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
        blake2b_g(v, 2, 7, 8, 13, m[s[12]], m[s[13]]);
        blake2b_g(v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
    }
    for (int i = 0; i < 8; ++i) {
        h[i] ^= v[i] ^ v[i + 8];
    }
}

uint64_t blake2b64(std::string_view text) {
    std::array<uint64_t, 8> h = kB2Iv;
    h[0] ^= 0x01010000ULL ^ uint64_t{8};  // fanout=1, depth=1, digest length 8
    const uint8_t* data = reinterpret_cast<const uint8_t*>(text.data());
    size_t remaining = text.size();
    uint64_t counter = 0;
    while (remaining > 128) {
        counter += 128;
        blake2b_compress(h, data, counter, false);
        data += 128;
        remaining -= 128;
    }
    std::array<uint8_t, 128> block{};
    if (remaining > 0) {
        std::memcpy(block.data(), data, remaining);
    }
    counter += static_cast<uint64_t>(remaining);
    blake2b_compress(h, block.data(), counter, true);
    // digest_size=8 keeps h[0] little-endian, which is the integer Python's
    // int.from_bytes(..., "little") returns.
    return h[0];
}

// ---------------------------------------------------------------- Seed derivation

class SeedDeriver {
public:
    explicit SeedDeriver(uint64_t root) : root_(root) {}

    uint64_t derive(const std::string& label,
                    std::initializer_list<int64_t> parts = {}) {
        uint64_t value = mix64(root_ ^ label_key(label) ^
                               (static_cast<uint64_t>(parts.size()) & kMask64));
        size_t index = 0;
        for (int64_t part : parts) {
            constexpr uint64_t multipliers[] = {
                0x9E3779B97F4A7C15ULL, 0xC2B2AE3D27D4EB4FULL,
                0x165667B19E3779F9ULL, 0xD1B54A32D192ED03ULL,
            };
            value = mix64(value ^ (static_cast<uint64_t>(part) *
                                   multipliers[index % 4]) ^
                          (0x94D049BB133111EBULL + static_cast<uint64_t>(index)));
            ++index;
        }
        return value;
    }

    uint64_t derive_child(uint64_t parent, const std::string& label,
                          std::initializer_list<int64_t> parts = {}) {
        uint64_t value = mix64(parent ^ label_key(label) ^
                               (static_cast<uint64_t>(parts.size()) & kMask64));
        size_t index = 0;
        for (int64_t part : parts) {
            constexpr uint64_t multipliers[] = {
                0x9E3779B97F4A7C15ULL, 0xC2B2AE3D27D4EB4FULL,
                0x165667B19E3779F9ULL, 0xD1B54A32D192ED03ULL,
            };
            value = mix64(value ^ (static_cast<uint64_t>(part) *
                                   multipliers[index % 4]) ^
                          (0x94D049BB133111EBULL + static_cast<uint64_t>(index)));
            ++index;
        }
        return value;
    }

private:
    uint64_t label_key(const std::string& label) {
        auto found = labels_.find(label);
        if (found != labels_.end()) {
            return found->second;
        }
        std::string text;
        text.reserve(14 + label.size());
        text.append("terrain-label:");
        text.append(label);
        const uint64_t key = blake2b64(text);
        if (labels_.size() >= 4096) {
            labels_.clear();
        }
        labels_.emplace(label, key);
        return key;
    }

    uint64_t root_;
    std::unordered_map<std::string, uint64_t> labels_;
};

constexpr double kPi = 3.141592653589793238462643383279502884;
constexpr int64_t kPlateCellSize = 256;
constexpr double kPlateJitter = 0.42;
constexpr int kPlateSearchRadius = 2;
constexpr double kMinMotionSpeed = 0.35;
constexpr double kMaxMotionSpeed = 1.0;
constexpr double kTransformBand = 0.35;
constexpr double kMinRelativeSpeed = 1e-12;

struct Plate {
    uint64_t plate_id = 0;
    int64_t lattice_x = 0;
    int64_t lattice_y = 0;
    double offset_x = 0.0;
    double offset_y = 0.0;
    double seed_x = 0.0;
    double seed_y = 0.0;
    bool continental = false;
    double age = 0.0;
    double thickness = 0.0;
    double motion_x = 0.0;
    double motion_y = 0.0;
};

using LatticeKey = std::pair<int64_t, int64_t>;

struct LatticeKeyHash {
    size_t operator()(const LatticeKey& key) const noexcept {
        uint64_t a = static_cast<uint64_t>(key.first);
        uint64_t b = static_cast<uint64_t>(key.second);
        return static_cast<size_t>(mix64(a ^ mix64(b)));
    }
};

struct NeighborPlate {
    Plate plate;
    double x = 0.0;
    double y = 0.0;
};

struct Neighborhood {
    std::array<NeighborPlate, 25> entries{};
};

struct Coord {
    bool is_int = false;
    int64_t integer = 0;
    double real = 0.0;

    static Coord from_int(int64_t value) {
        Coord c;
        c.is_int = true;
        c.integer = value;
        c.real = static_cast<double>(value);
        return c;
    }

    static Coord from_double(double value) {
        if (!std::isfinite(value)) {
            throw py::value_error("coordinate must be finite");
        }
        constexpr double two63 = 9223372036854775808.0;
        if (std::floor(value) == value && value >= -two63 && value < two63) {
            return from_int(static_cast<int64_t>(value));
        }
        Coord c;
        c.is_int = false;
        c.real = value;
        return c;
    }

    double as_double() const {
        return is_int ? real : real;
    }
};

Coord parse_coordinate(py::handle object, const char* name) {
    if (PyBool_Check(object.ptr())) {
        throw py::type_error(std::string(name) +
                             " must be an integer or finite float");
    }
    if (PyLong_Check(object.ptr())) {
        int overflow = 0;
        long long value = PyLong_AsLongLongAndOverflow(object.ptr(), &overflow);
        if (overflow != 0 || (value == -1 && PyErr_Occurred())) {
            PyErr_Clear();
            throw py::value_error(std::string(name) +
                                  " is outside the native int64 coordinate range");
        }
        return Coord::from_int(static_cast<int64_t>(value));
    }
    if (PyFloat_Check(object.ptr())) {
        return Coord::from_double(PyFloat_AS_DOUBLE(object.ptr()));
    }
    throw py::type_error(std::string(name) +
                         " must be an integer or finite float");
}

struct PlateSampleView {
    Coord x;
    Coord y;
    uint64_t plate_id = 0;
    uint64_t neighbor_id = 0;
    uint64_t pair_id = 0;
    bool continental = false;
    double age = 0.0;
    double thickness = 0.0;
    double motion_x = 0.0;
    double motion_y = 0.0;
    double neighbor_motion_x = 0.0;
    double neighbor_motion_y = 0.0;
    double boundary_distance = 0.0;
    std::string boundary_kind;
    double relative_motion_x = 0.0;
    double relative_motion_y = 0.0;
    double relative_normal_motion = 0.0;
};

class TerrainField {
public:
    explicit TerrainField(uint64_t root) : seeds_(root) {}

    double elevation(const Coord& x, const Coord& y) {
        return elevation_from_sample(sample_plate(x, y));
    }

    std::pair<double, double> sample(const Coord& x, const Coord& y) {
        const double elevation_value = elevation(x, y);
        constexpr double step = 4.0;
        const double east = elevation(Coord::from_double(x.as_double() + step),
                                      Coord::from_double(y.as_double()));
        const double west = elevation(Coord::from_double(x.as_double() - step),
                                      Coord::from_double(y.as_double()));
        const double north = elevation(Coord::from_double(x.as_double()),
                                       Coord::from_double(y.as_double() + step));
        const double south = elevation(Coord::from_double(x.as_double()),
                                       Coord::from_double(y.as_double() - step));
        const double gradient_x = (east - west) / (2.0 * step);
        const double gradient_y = (north - south) / (2.0 * step);
        const double gradient = std::hypot(gradient_x, gradient_y);
        const double slope = clamp(std::tanh(gradient / 0.04), 0.0, 1.0);
        return {elevation_value, slope};
    }

private:
    static double clamp(double value, double low, double high) {
        if (value < low) return low;
        if (value > high) return high;
        return value;
    }

    static double smoothstep(double value) {
        return value * value * (3.0 - 2.0 * value);
    }

    uint64_t hash_u64(uint64_t seed, int64_t x, int64_t y) const {
        uint64_t value = seed;
        value ^= static_cast<uint64_t>(x) * 0x9E3779B97F4A7C15ULL;
        value ^= static_cast<uint64_t>(y) * 0xC2B2AE3D27D4EB4FULL;
        return mix64(value);
    }

    double value_noise(uint64_t seed, double x, double y, double scale) const {
        const double grid_x = x / scale;
        const double grid_y = y / scale;
        const double floor_x = std::floor(grid_x);
        const double floor_y = std::floor(grid_y);
        constexpr double two63 = 9223372036854775808.0;
        if (floor_x < -two63 || floor_x >= two63 ||
            floor_y < -two63 || floor_y >= two63) {
            throw py::value_error("noise coordinate lattice is outside int64 range");
        }
        const int64_t x0 = static_cast<int64_t>(floor_x);
        const int64_t y0 = static_cast<int64_t>(floor_y);
        const double raw_x = grid_x - floor_x;
        const double raw_y = grid_y - floor_y;
        const double tx = raw_x * raw_x * (3.0 - 2.0 * raw_x);
        const double ty = raw_y * raw_y * (3.0 - 2.0 * raw_y);

        auto corner = [&](int64_t ix, int64_t iy) {
            return static_cast<double>(hash_u64(seed, ix, iy) >> 11) * kUnit53;
        };
        const double v00 = corner(x0, y0);
        const double v10 = corner(x0 + 1, y0);
        const double v01 = corner(x0, y0 + 1);
        const double v11 = corner(x0 + 1, y0 + 1);
        const double a = v00 + (v10 - v00) * tx;
        const double b = v01 + (v11 - v01) * tx;
        return a + (b - a) * ty;
    }

    double octave_noise(uint64_t parent, const std::string& label, double x,
                        double y, double scale, int octaves, bool ridged) {
        double total = 0.0;
        double weight = 1.0;
        double total_weight = 0.0;
        double current_scale = scale;
        for (int octave = 0; octave < octaves; ++octave) {
            const uint64_t seed =
                seeds_.derive_child(parent, label, {static_cast<int64_t>(octave)});
            double value = value_noise(seed, x, y, current_scale);
            if (ridged) {
                value = 1.0 - std::abs(2.0 * value - 1.0);
            }
            total += weight * value;
            total_weight += weight;
            weight *= 0.5;
            current_scale /= 2.0;
        }
        return total / total_weight;
    }

    const Plate& plate_at(int64_t lattice_x, int64_t lattice_y) {
        const LatticeKey key{lattice_x, lattice_y};
        auto found = plates_.find(key);
        if (found != plates_.end()) {
            return found->second;
        }
        if (plates_.size() >= 65536) {
            plates_.clear();
        }
        const uint64_t plate_id = seeds_.derive("plate:id", {lattice_x, lattice_y});
        auto unit = [&](const char* label) {
            return unit_from_seed(seeds_.derive_child(plate_id, label));
        };
        Plate plate;
        plate.plate_id = plate_id;
        plate.lattice_x = lattice_x;
        plate.lattice_y = lattice_y;
        plate.offset_x =
            (0.5 + (2.0 * unit("seed-x") - 1.0) * kPlateJitter) * 256.0;
        plate.offset_y =
            (0.5 + (2.0 * unit("seed-y") - 1.0) * kPlateJitter) * 256.0;
        const double angle = 2.0 * kPi * unit("motion-angle");
        const double speed =
            kMinMotionSpeed + (kMaxMotionSpeed - kMinMotionSpeed) * unit("motion-speed");
        plate.seed_x = static_cast<double>(lattice_x) * 256.0 + plate.offset_x;
        plate.seed_y = static_cast<double>(lattice_y) * 256.0 + plate.offset_y;
        plate.continental = unit("type") < 0.5;
        plate.age = unit("age");
        plate.thickness = unit("thickness");
        plate.motion_x = std::cos(angle) * speed;
        plate.motion_y = std::sin(angle) * speed;
        const auto [inserted, _] = plates_.emplace(key, plate);
        return inserted->second;
    }

    const Neighborhood& neighborhood(int64_t base_x, int64_t base_y) {
        const LatticeKey key{base_x, base_y};
        auto found = neighborhoods_.find(key);
        if (found != neighborhoods_.end()) {
            return found->second;
        }
        if (neighborhoods_.size() >= 4096) {
            neighborhoods_.clear();
        }
        Neighborhood result;
        size_t index = 0;
        for (int dy = -kPlateSearchRadius; dy <= kPlateSearchRadius; ++dy) {
            for (int dx = -kPlateSearchRadius; dx <= kPlateSearchRadius; ++dx) {
                const int64_t cell_x = base_x + dx;
                const int64_t cell_y = base_y + dy;
                const Plate& plate = plate_at(cell_x, cell_y);
                NeighborPlate& entry = result.entries[index++];
                entry.plate = plate;
                entry.x = static_cast<double>(cell_x - base_x) * 256.0 + plate.offset_x;
                entry.y = static_cast<double>(cell_y - base_y) * 256.0 + plate.offset_y;
            }
        }
        const auto [inserted, _] = neighborhoods_.emplace(key, result);
        return inserted->second;
    }

    PlateSampleView sample_plate(const Coord& x, const Coord& y) {
        int64_t base_x = 0;
        int64_t base_y = 0;
        double local_x = 0.0;
        double local_y = 0.0;
        if (x.is_int) {
            int64_t remainder = x.integer % kPlateCellSize;
            base_x = x.integer / kPlateCellSize;
            if (remainder < 0) {
                remainder += kPlateCellSize;
                --base_x;
            }
            local_x = static_cast<double>(remainder);
        } else {
            const double scaled = x.real / 256.0;
            const double floored = std::floor(scaled);
            constexpr double two63 = 9223372036854775808.0;
            if (floored < -two63 || floored >= two63) {
                throw py::value_error("plate coordinate is outside int64 range");
            }
            base_x = static_cast<int64_t>(floored);
            local_x = x.real - static_cast<double>(base_x) * 256.0;
        }
        if (y.is_int) {
            int64_t remainder = y.integer % kPlateCellSize;
            base_y = y.integer / kPlateCellSize;
            if (remainder < 0) {
                remainder += kPlateCellSize;
                --base_y;
            }
            local_y = static_cast<double>(remainder);
        } else {
            const double scaled = y.real / 256.0;
            const double floored = std::floor(scaled);
            constexpr double two63 = 9223372036854775808.0;
            if (floored < -two63 || floored >= two63) {
                throw py::value_error("plate coordinate is outside int64 range");
            }
            base_y = static_cast<int64_t>(floored);
            local_y = y.real - static_cast<double>(base_y) * 256.0;
        }

        const Neighborhood& entries = neighborhood(base_x, base_y);
        bool have_own = false;
        double own_distance = 0.0;
        uint64_t own_id = 0;
        size_t own_index = 0;
        for (size_t i = 0; i < entries.entries.size(); ++i) {
            const NeighborPlate& entry = entries.entries[i];
            const double dx = entry.x - local_x;
            const double dy = entry.y - local_y;
            const double distance = dx * dx + dy * dy;
            if (!have_own || distance < own_distance ||
                (distance == own_distance && entry.plate.plate_id < own_id)) {
                have_own = true;
                own_distance = distance;
                own_id = entry.plate.plate_id;
                own_index = i;
            }
        }
        const NeighborPlate& own_entry = entries.entries[own_index];
        const Plate& own = own_entry.plate;

        bool have_edge = false;
        double edge_distance = 0.0;
        uint64_t edge_plate_id = 0;
        size_t edge_index = 0;
        double normal_x = 0.0;
        double normal_y = 0.0;
        for (size_t i = 0; i < entries.entries.size(); ++i) {
            const NeighborPlate& entry = entries.entries[i];
            if (entry.plate.plate_id == own.plate_id) {
                continue;
            }
            const double edge_x = entry.x - own_entry.x;
            const double edge_y = entry.y - own_entry.y;
            const double separation = std::hypot(edge_x, edge_y);
            if (separation <= 0.0) {
                continue;
            }
            const double nx = edge_x / separation;
            const double ny = edge_y / separation;
            const double mid_x = 0.5 * (own_entry.x + entry.x);
            const double mid_y = 0.5 * (own_entry.y + entry.y);
            const double signed_distance =
                (local_x - mid_x) * nx + (local_y - mid_y) * ny;
            const double distance = std::max(0.0, -signed_distance);
            if (!have_edge || distance < edge_distance ||
                (distance == edge_distance &&
                 entry.plate.plate_id < edge_plate_id)) {
                have_edge = true;
                edge_distance = distance;
                edge_plate_id = entry.plate.plate_id;
                edge_index = i;
                normal_x = nx;
                normal_y = ny;
            }
        }
        const Plate& other = entries.entries[edge_index].plate;
        const double relative_x = other.motion_x - own.motion_x;
        const double relative_y = other.motion_y - own.motion_y;
        const double relative_speed = std::hypot(relative_x, relative_y);
        const double relative_normal = relative_x * normal_x + relative_y * normal_y;
        std::string boundary_kind;
        if (relative_speed <= kMinRelativeSpeed) {
            boundary_kind = "transform";
        } else if (relative_normal < -kTransformBand * relative_speed) {
            boundary_kind = "collision";
        } else if (relative_normal > kTransformBand * relative_speed) {
            boundary_kind = "rift";
        } else {
            boundary_kind = "transform";
        }
        const uint64_t pair_id =
            own.plate_id < other.plate_id
                ? seeds_.derive_child(own.plate_id, "plate:pair", {static_cast<int64_t>(other.plate_id)})
                : seeds_.derive_child(other.plate_id, "plate:pair", {static_cast<int64_t>(own.plate_id)});

        PlateSampleView out;
        out.x = x;
        out.y = y;
        out.plate_id = own.plate_id;
        out.neighbor_id = other.plate_id;
        out.pair_id = pair_id;
        out.continental = own.continental;
        out.age = own.age;
        out.thickness = own.thickness;
        out.motion_x = own.motion_x;
        out.motion_y = own.motion_y;
        out.neighbor_motion_x = other.motion_x;
        out.neighbor_motion_y = other.motion_y;
        out.boundary_distance = edge_distance;
        out.boundary_kind = std::move(boundary_kind);
        out.relative_motion_x = relative_x;
        out.relative_motion_y = relative_y;
        out.relative_normal_motion = relative_normal;
        return out;
    }

    double normal_motion_strength(const PlateSampleView& sample,
                                  bool collision) const {
        const double speed =
            std::hypot(sample.relative_motion_x, sample.relative_motion_y);
        if (speed <= 1e-12) {
            return 0.0;
        }
        const double projected = collision
                                     ? -sample.relative_normal_motion / speed
                                     : sample.relative_normal_motion / speed;
        if (projected <= kTransformBand) {
            return 0.0;
        }
        return clamp((projected - kTransformBand) / (1.0 - kTransformBand),
                     0.0, 1.0);
    }

    double elevation_from_sample(const PlateSampleView& sample) {
        const double x = sample.x.as_double();
        const double y = sample.y.as_double();
        const double interiorness = smoothstep(
            clamp(sample.boundary_distance / 64.0, 0.0, 1.0));
        const double boundary_weight = 1.0 - interiorness;
        double elevation = 0.0 + interiorness *
            (sample.continental
                 ? 0.26 + 0.16 * sample.thickness + 0.12 * sample.age
                 : -(0.42 + 0.22 * sample.age + 0.12 * sample.thickness));
        if (boundary_weight > 0.0) {
            const double collision =
                sample.boundary_kind == "collision"
                    ? normal_motion_strength(sample, true)
                    : 0.0;
            const double rift =
                sample.boundary_kind == "rift"
                    ? normal_motion_strength(sample, false)
                    : 0.0;
            elevation += 0.42 * collision * boundary_weight;
            elevation -= 0.26 * rift * boundary_weight;
            const double coast = octave_noise(
                sample.pair_id, "elevation:coast", x, y, 48.0, 3, false);
            elevation += 0.12 * (2.0 * coast - 1.0) * boundary_weight;
            if (collision > 0.0) {
                const double ridge = octave_noise(
                    sample.pair_id, "elevation:ridge", x, y, 64.0, 3, true);
                elevation += 0.28 * collision * ridge * boundary_weight;
            }
        }
        if (interiorness > 0.0) {
            const double detail = octave_noise(
                sample.plate_id, "elevation:interior", x, y, 160.0, 3, false);
            elevation += 0.06 * (2.0 * detail - 1.0) * interiorness;
        }
        return clamp(elevation, -1.0, 1.0);
    }

    SeedDeriver seeds_;
    std::unordered_map<LatticeKey, Plate, LatticeKeyHash> plates_;
    std::unordered_map<LatticeKey, Neighborhood, LatticeKeyHash> neighborhoods_;
};

// ---------------------------------------------------------------- Life pass 1

struct LifeSpecies {
    std::string key;
    bool has_flock = false;
    double perch_fraction = 0.0;
    double foraging_fraction = 0.0;
    double flight_fraction = 0.0;
    double rest_fraction = 0.0;
    std::optional<std::string> forage_species;
    std::optional<std::string> prey_species;
    bool forage_link_ok = false;
    bool prey_link_ok = false;
    double maintenance_per_day = 0.0;
    double activity_per_day = 0.0;
    double max_reserve = 0.0;
    double hunger_fraction = 0.0;
    double max_intake_multiplier = 0.0;
    double feeding_interval_days = 0.0;
    double carcass_energy_fraction = 0.0;
};

struct LifeAgent {
    std::string id;
    std::string species;
    int64_t x = 0;
    int64_t y = 0;
    bool has_energy = false;
    double energy = 0.0;
    double age = 0.0;
    double next_feed_at = 0.0;
    double activity_factor = 0.0;
    double assimilation = 0.0;
    int state_code = 0;  // 0 perched/default, 1 foraging, 2 flight/other
    bool moved = false;
    double body_reserve = 0.0;
    bool alive = true;
    bool updated = false;
};

struct LifeResult {
    std::vector<std::string> removals;
    std::vector<std::pair<std::string, double>> biomass_updates;
    long long changed = 0;
    long long died = 0;
    long long kills = 0;
};

py::tuple checked_tuple(py::handle object, const char* what, size_t expected) {
    if (!PyTuple_Check(object.ptr())) {
        throw py::type_error(std::string(what) + " must be a tuple");
    }
    py::tuple tuple = py::reinterpret_borrow<py::tuple>(object);
    if (tuple.size() != expected) {
        throw py::value_error(std::string(what) + " has an unexpected length");
    }
    return tuple;
}

LifeSpecies parse_species(py::handle object) {
    py::tuple tuple = checked_tuple(object, "life species row", 17);
    auto optional_string = [&](size_t index) -> std::optional<std::string> {
        if (tuple[index].is_none()) {
            return std::nullopt;
        }
        return tuple[index].cast<std::string>();
    };
    LifeSpecies out;
    out.key = tuple[0].cast<std::string>();
    out.has_flock = tuple[1].cast<bool>();
    out.perch_fraction = tuple[2].cast<double>();
    out.foraging_fraction = tuple[3].cast<double>();
    out.flight_fraction = tuple[4].cast<double>();
    out.rest_fraction = tuple[5].cast<double>();
    out.forage_species = optional_string(6);
    out.prey_species = optional_string(7);
    out.forage_link_ok = tuple[8].cast<bool>();
    out.prey_link_ok = tuple[9].cast<bool>();
    out.maintenance_per_day = tuple[10].cast<double>();
    out.activity_per_day = tuple[11].cast<double>();
    out.max_reserve = tuple[12].cast<double>();
    out.hunger_fraction = tuple[13].cast<double>();
    out.max_intake_multiplier = tuple[14].cast<double>();
    out.feeding_interval_days = tuple[15].cast<double>();
    out.carcass_energy_fraction = tuple[16].cast<double>();
    return out;
}

LifeAgent parse_agent(py::handle object) {
    py::tuple tuple = checked_tuple(object, "life agent row", 12);
    LifeAgent out;
    out.id = tuple[0].cast<std::string>();
    out.species = tuple[1].cast<std::string>();
    out.x = tuple[2].cast<int64_t>();
    out.y = tuple[3].cast<int64_t>();
    if (!tuple[4].is_none()) {
        out.has_energy = true;
        out.energy = tuple[4].cast<double>();
    }
    out.age = tuple[5].cast<double>();
    out.next_feed_at = tuple[6].cast<double>();
    out.activity_factor = tuple[7].cast<double>();
    out.assimilation = tuple[8].cast<double>();
    out.state_code = tuple[9].cast<int>();
    out.moved = tuple[10].cast<bool>();
    out.body_reserve = tuple[11].cast<double>();
    return out;
}

py::tuple life_pass(py::list species_list, py::list agent_list,
                    py::dict forage_fields, double now, double dt_days,
                    double seconds_per_day) {
    std::vector<LifeSpecies> species;
    species.reserve(species_list.size());
    for (py::handle item : species_list) {
        species.push_back(parse_species(item));
    }
    std::vector<LifeAgent> agents;
    agents.reserve(agent_list.size());
    for (py::handle item : agent_list) {
        agents.push_back(parse_agent(item));
    }
    struct ForageState {
        double g_max = 0.0;
        double biomass = 0.0;
        bool touched = false;
    };
    std::unordered_map<std::string, ForageState> fields;
    for (auto item : forage_fields) {
        const std::string key = py::str(item.first);
        py::tuple value =
            checked_tuple(item.second, "forage field row", 2);
        ForageState state;
        state.g_max = value[0].cast<double>();
        state.biomass = value[1].cast<double>();
        fields.emplace(key, state);
    }
    LifeResult result;

    for (const LifeSpecies& sp : species) {
        for (LifeAgent& agent : agents) {
            if (!agent.alive || agent.species != sp.key || !agent.has_energy) {
                continue;
            }
            double activity_multiplier = 0.0;
            bool forage_gate = false;
            if (sp.has_flock) {
                if (agent.state_code == 1) {
                    activity_multiplier = sp.foraging_fraction;
                    forage_gate = sp.forage_species.has_value();
                } else if (agent.state_code == 0) {
                    activity_multiplier = sp.perch_fraction;
                    forage_gate = false;
                } else {
                    activity_multiplier = sp.flight_fraction;
                    forage_gate = false;
                }
            } else {
                activity_multiplier = agent.moved ? 1.0 : sp.rest_fraction;
                forage_gate = sp.forage_species.has_value();
            }
            double energy = agent.energy - (
                sp.maintenance_per_day * dt_days
                + sp.activity_per_day * agent.activity_factor * dt_days *
                      activity_multiplier);
            double next_feed_at = agent.next_feed_at;

            if (forage_gate) {
                const std::string& forage_key = *sp.forage_species;
                auto field_found = fields.find(forage_key);
                if (sp.forage_link_ok && field_found != fields.end()) {
                    ForageState& field_value = field_found->second;
                    const double efficiency = agent.assimilation;
                    const double gross_cap =
                        sp.max_intake_multiplier *
                        (sp.maintenance_per_day +
                         sp.activity_per_day * agent.activity_factor) *
                        agent.activity_factor * dt_days /
                        std::max(efficiency, 0.001);
                    const double deficit = std::max(0.0, sp.max_reserve - energy);
                    const double request =
                        std::min(gross_cap, deficit / std::max(efficiency, 0.001));
                    if (request > 0.0) {
                        const double taken = std::min(field_value.biomass, request);
                        field_value.biomass -= taken;
                        if (field_value.g_max > 0.0) {
                            field_value.biomass =
                                std::min(field_value.g_max,
                                         std::max(0.0, field_value.biomass));
                        } else {
                            field_value.biomass = 0.0;
                        }
                        field_value.touched = true;
                        energy += taken * efficiency;
                    }
                }
            } else if (sp.prey_species.has_value()) {
                if (now >= agent.next_feed_at &&
                    energy < sp.max_reserve * sp.hunger_fraction &&
                    sp.prey_link_ok) {
                    const std::string& prey_species = *sp.prey_species;
                    int best_index = -1;
                    long long best_distance = 0;
                    for (size_t i = 0; i < agents.size(); ++i) {
                        const LifeAgent& other = agents[i];
                        if (!other.alive ||
                            other.species != prey_species ||
                            other.id == agent.id ||
                            (other.has_energy && other.energy == 0.0)) {
                            continue;
                        }
                        const long long dx = other.x - agent.x;
                        const long long dy = other.y - agent.y;
                        const long long distance =
                            (dx < 0 ? -dx : dx) + (dy < 0 ? -dy : dy);
                        if (best_index < 0 || distance < best_distance ||
                            (distance == best_distance &&
                             other.id < agents[static_cast<size_t>(best_index)].id)) {
                            best_index = static_cast<int>(i);
                            best_distance = distance;
                        }
                    }
                    if (best_index >= 0) {
                        LifeAgent& victim = agents[static_cast<size_t>(best_index)];
                        const double body_energy =
                            victim.has_energy
                                ? victim.energy
                                : victim.body_reserve *
                                      sp.carcass_energy_fraction;
                        victim.alive = false;
                        result.removals.push_back(victim.id);
                        ++result.died;
                        ++result.kills;
                        ++result.changed;
                        if (body_energy > 0.0) {
                            energy = std::min(
                                sp.max_reserve,
                                energy + body_energy * agent.assimilation);
                        }
                        const double interval_days =
                            sp.feeding_interval_days /
                            std::max(agent.activity_factor, 0.1);
                        next_feed_at = now + interval_days * seconds_per_day;
                    }
                }
            }

            const double age = agent.age + dt_days;
            if (energy <= 0.0) {
                agent.alive = false;
                result.removals.push_back(agent.id);
                ++result.died;
                ++result.changed;
            } else {
                agent.energy = energy;
                agent.age = age;
                agent.next_feed_at = next_feed_at;
                agent.updated = true;
                ++result.changed;
            }
        }
    }
    py::list updates;
    for (const LifeAgent& agent : agents) {
        if (agent.alive && agent.updated) {
            updates.append(py::make_tuple(agent.id, agent.energy, agent.age,
                                          agent.next_feed_at));
        }
    }
    py::list removals;
    for (const std::string& id : result.removals) {
        removals.append(py::str(id));
    }
    std::vector<std::string> touched_keys;
    touched_keys.reserve(fields.size());
    for (const auto& item : fields) {
        if (item.second.touched) {
            touched_keys.push_back(item.first);
        }
    }
    std::sort(touched_keys.begin(), touched_keys.end());
    py::list biomass_updates;
    for (const std::string& key : touched_keys) {
        biomass_updates.append(py::make_tuple(key, fields[key].biomass));
    }
    return py::make_tuple(updates, removals, biomass_updates, result.changed,
                          result.died, result.kills);
}

// ---------------------------------------------------------------- Movement proxy

struct MoveTraits {
    bool flies = false;
    double cadence_base = 0.0;
    double cadence_span = 0.0;
    double turn_chance = 0.0;
    std::vector<int64_t> stride_options;
    std::vector<double> stride_weights;

    int64_t choose_stride(double roll) const {
        double total = 0.0;
        for (double weight : stride_weights) {
            total += weight;
        }
        const double target =
            std::max(0.0, std::min(1.0, roll)) * total;
        double cumulative = 0.0;
        for (size_t i = 0; i < stride_options.size(); ++i) {
            cumulative += stride_weights[i];
            if (target < cumulative) {
                return stride_options[i];
            }
        }
        return stride_options.back();
    }
};

struct MoveAgent {
    std::string id;
    std::string kind;
    int64_t x = 0;
    int64_t y = 0;
    int facing = 0;
    double next_move_at = 0.0;
    int64_t sequence = 0;
    uint64_t seed_base = 0;
    bool dirty = false;
};

constexpr const char* kFacingNames[4] = {"north", "east", "south", "west"};
constexpr int kFacingDx[4] = {0, 1, 0, -1};
constexpr int kFacingDy[4] = {-1, 0, 1, 0};

int facing_index(const std::string& facing) {
    for (int i = 0; i < 4; ++i) {
        if (facing == kFacingNames[i]) {
            return i;
        }
    }
    throw py::value_error("unknown creature facing passed to native movement");
}

MoveTraits parse_move_traits(py::handle object) {
    py::tuple tuple = checked_tuple(object, "movement traits row", 6);
    MoveTraits traits;
    traits.flies = tuple[0].cast<bool>();
    traits.cadence_base = tuple[1].cast<double>();
    traits.cadence_span = tuple[2].cast<double>();
    traits.turn_chance = tuple[3].cast<double>();
    for (py::handle item : tuple[4].cast<py::iterable>()) {
        traits.stride_options.push_back(item.cast<int64_t>());
    }
    for (py::handle item : tuple[5].cast<py::iterable>()) {
        traits.stride_weights.push_back(item.cast<double>());
    }
    if (traits.stride_options.empty() ||
        traits.stride_options.size() != traits.stride_weights.size()) {
        throw py::value_error("invalid stride distribution passed to native movement");
    }
    return traits;
}

MoveAgent parse_move_agent(py::handle object) {
    py::tuple tuple = checked_tuple(object, "movement agent row", 7);
    MoveAgent agent;
    agent.id = tuple[0].cast<std::string>();
    agent.kind = tuple[1].cast<std::string>();
    agent.x = tuple[2].cast<int64_t>();
    agent.y = tuple[3].cast<int64_t>();
    agent.facing = facing_index(tuple[4].cast<std::string>());
    agent.next_move_at = tuple[5].cast<double>();
    agent.sequence = tuple[6].cast<int64_t>();
    agent.seed_base = blake2b64(agent.id);
    return agent;
}

py::tuple advance_pool(uint64_t root_key, py::dict traits_map,
                       py::list agent_list, double now, py::object probe) {
    SeedDeriver seeds(root_key);
    std::unordered_map<std::string, MoveTraits> traits;
    for (auto item : traits_map) {
        traits.emplace(py::str(item.first), parse_move_traits(item.second));
    }
    std::vector<MoveAgent> agents;
    agents.reserve(agent_list.size());
    for (py::handle item : agent_list) {
        agents.push_back(parse_move_agent(item));
    }

    auto roll = [&](const char* label, const MoveAgent& agent,
                    int64_t sequence) -> double {
        return unit_from_seed(seeds.derive(
            label, {static_cast<int64_t>(agent.seed_base), sequence}));
    };
    auto cadence = [&](const MoveAgent& agent, int64_t sequence) -> double {
        const MoveTraits& trait = traits.at(agent.kind);
        return trait.cadence_base +
               trait.cadence_span *
                   roll("creatures/v1/cadence", agent, sequence);
    };

    long long changed = 0;
    long long moved = 0;
    long long generated = 0;
    for (MoveAgent& agent : agents) {
        const MoveTraits& trait = traits.at(agent.kind);
        if (agent.next_move_at <= 0.0) {
            agent.next_move_at = now;
            agent.dirty = true;
        }
        int actions = 0;
        while (now >= agent.next_move_at && actions < 4) {
            const int64_t sequence = agent.sequence;
            if (roll("creatures/v1/turn", agent, sequence) <
                trait.turn_chance) {
                const double direction_roll =
                    roll("creatures/v1/direction", agent, sequence);
                agent.facing =
                    static_cast<int>(direction_roll * 4.0) % 4;
            }
            const int64_t stride = trait.choose_stride(
                roll("creatures/v1/stride", agent, sequence));
            const int dx = kFacingDx[agent.facing];
            const int dy = kFacingDy[agent.facing];
            int did_move = 0;
            for (int64_t step = 0; step < stride; ++step) {
                const int64_t target_x = agent.x + dx;
                const int64_t target_y = agent.y + dy;
                bool allowed = true;
                if (!trait.flies) {
                    py::tuple answer =
                        probe(target_x, target_y).cast<py::tuple>();
                    if (answer.size() != 2) {
                        throw py::value_error(
                            "movement probe must return (allowed, created)");
                    }
                    allowed = answer[0].cast<bool>();
                    generated += answer[1].cast<bool>() ? 1 : 0;
                }
                if (!allowed) {
                    break;
                }
                agent.x = target_x;
                agent.y = target_y;
                ++did_move;
            }
            if (did_move > 0) {
                ++moved;
            }
            const double step_cadence = cadence(agent, sequence);
            agent.next_move_at += step_cadence;
            agent.sequence = sequence + 1;
            agent.dirty = true;
            ++actions;
        }
        if (now >= agent.next_move_at) {
            agent.next_move_at = now + cadence(agent, agent.sequence);
            agent.dirty = true;
        }
        if (agent.dirty) {
            ++changed;
        }
    }
    py::list updates;
    for (const MoveAgent& agent : agents) {
        if (agent.dirty) {
            updates.append(py::make_tuple(
                agent.id, agent.x, agent.y,
                std::string(kFacingNames[agent.facing]), agent.next_move_at,
                agent.sequence));
        }
    }
    return py::make_tuple(updates, changed, moved, generated);
}

py::object fast_replace(py::object original, py::dict changes) {
    PyTypeObject* type = Py_TYPE(original.ptr());
    PyObject* raw_copy = type->tp_alloc(type, 0);
    if (raw_copy == nullptr) {
        throw py::error_already_set();
    }
    py::object copy = py::reinterpret_steal<py::object>(raw_copy);
    py::object slots;
    try {
        slots = py::getattr(py::handle(reinterpret_cast<PyObject*>(type)),
                            "__slots__");
    } catch (const py::error_already_set&) {
        throw py::type_error("fast_replace requires a class with __slots__");
    }

    auto copy_slot = [&](py::handle name) {
        PyObject* value = PyObject_GetAttr(original.ptr(), name.ptr());
        if (value == nullptr) {
            throw py::error_already_set();
        }
        const int status =
            PyObject_GenericSetAttr(copy.ptr(), name.ptr(), value);
        Py_DECREF(value);
        if (status < 0) {
            throw py::error_already_set();
        }
    };

    if (py::isinstance<py::str>(slots)) {
        copy_slot(slots);
    } else {
        for (py::handle name : slots) {
            copy_slot(name);
        }
    }
    for (auto item : changes) {
        if (PyObject_GenericSetAttr(copy.ptr(), item.first.ptr(),
                                    item.second.ptr()) < 0) {
            throw py::error_already_set();
        }
    }
    return copy;
}

}  // namespace

PYBIND11_MODULE(_native, module) {
    module.doc() =
        "Deterministic C++20 kernels for Windless Land ecology and terrain.";
    module.attr("__version__") = "0.6.0+native.1";
    module.attr("compiler") = "gcc/" __VERSION__;
    module.attr("cpp_standard") = 202002L;
    module.def(
        "seed_value64",
        [](py::bytes value) {
            std::string text = value;
            return py::int_(blake2b64(text));
        },
        py::arg("utf8_bytes"));

    py::class_<TerrainField>(module, "TerrainField")
        .def(py::init<uint64_t>(), py::arg("root_key"))
        .def(
            "elevation",
            [](TerrainField& self, py::object x, py::object y) {
                return self.elevation(parse_coordinate(x, "x"),
                                      parse_coordinate(y, "y"));
            },
            py::arg("x"), py::arg("y"))
        .def(
            "sample",
            [](TerrainField& self, py::object x, py::object y) {
                return self.sample(parse_coordinate(x, "x"),
                                   parse_coordinate(y, "y"));
            },
            py::arg("x"), py::arg("y"));

    module.def(
        "life_pass", &life_pass, py::arg("species"), py::arg("agents"),
        py::arg("forage_fields"), py::arg("now"), py::arg("dt_days"),
        py::arg("seconds_per_day"),
        "Run pass one of ecology life simulation without Python callbacks.");
    module.def(
        "fast_replace", &fast_replace, py::arg("original"), py::arg("changes"),
        "Copy a slots-based frozen dataclass and replace validated slot values.");
    module.def(
        "advance_pool", &advance_pool, py::arg("root_key"), py::arg("traits"),
        py::arg("agents"), py::arg("now"), py::arg("probe"),
        "Advance a CreatureAgentPool movement proxy with Python probe callbacks.");
}
