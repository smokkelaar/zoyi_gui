#pragma once
#include <common.hpp>
#include <memory>
#include <vector>
#include <string>
std::string hex(const std::vector<uint8_t>& bytes);
namespace SAP { json decode(std::vector<uint8_t>&); json encode(const json&); }
namespace ISO2 { json decode(std::vector<uint8_t>&); json encode(const json&); }
namespace DIN { json decode(std::vector<uint8_t>&); json encode(const json&); }
