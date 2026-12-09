#include <string>

namespace stlp_std {
template <int Size> struct Sample {
  int field;
};
}

struct Modern {
  int field;
};

stlp_std::Sample<8> matched{42};
stlp_std::Sample<8> matched_iterator{43};
stlp_std::Sample<8> hidden{44};
stlp_std::Sample<8> unmatched{13};
Modern modern{5};
std::string native;
int* unmatched_pointer = nullptr;

int main() { return matched.field; }
