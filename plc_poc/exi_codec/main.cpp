// Bounded one-shot protocol codec. No sockets or device access.
#include "codec.hpp"
#include <iostream>
#include <cctype>
std::string hex(const std::vector<uint8_t>& bytes) {
    const char* digits="0123456789abcdef"; std::string out; out.reserve(bytes.size()*2);
    for(auto byte:bytes){out+=digits[byte>>4];out+=digits[byte&15];} return out;
}
int main(int argc,char** argv) {
    try {
        if(argc!=3)throw std::runtime_error("Usage: hlc_exi decode|encode SAP|ISO2|DIN (data on stdin)");
        std::string input; char c;
        while(std::cin.get(c)){if(input.size()>=262144)throw std::runtime_error("Input too large");input+=c;}
        json result;
        std::string schema=argv[2], mode=argv[1];
        if(mode=="decode"){
            std::string value;for(unsigned char ch:input)if(!std::isspace(ch))value+=char(ch);
            if(value.empty()||value.size()%2)throw std::runtime_error("Invalid hexadecimal input");
            std::vector<uint8_t> bytes;
            for(size_t i=0;i<value.size();i+=2){
                if(!std::isxdigit(static_cast<unsigned char>(value[i]))||!std::isxdigit(static_cast<unsigned char>(value[i+1])))throw std::runtime_error("Invalid hexadecimal input");
                bytes.push_back(static_cast<uint8_t>(std::stoul(value.substr(i,2),nullptr,16)));
            }
            if(schema=="SAP")result=SAP::decode(bytes);else if(schema=="ISO2")result=ISO2::decode(bytes);else if(schema=="DIN")result=DIN::decode(bytes);else throw std::runtime_error("Unsupported schema");
        }else if(mode=="encode"){
            auto doc=json::parse(input);
            if(schema=="SAP")result=SAP::encode(doc);else if(schema=="ISO2")result=ISO2::encode(doc);else if(schema=="DIN")result=DIN::encode(doc);else throw std::runtime_error("Unsupported schema");
        }else throw std::runtime_error("Unsupported operation");
        std::cout<<result.dump()<<std::endl;return 0;
    }catch(const std::exception& error){std::cout<<json{{"ok",false},{"error",error.what()}}.dump()<<std::endl;return 1;}
}
