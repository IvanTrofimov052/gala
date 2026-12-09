struct Foo {
  struct Bar {};
  static constexpr int bar = 47;
  static int mutable_bar;
};

Foo::Bar bar;
Foo foo;
int Foo::mutable_bar = 42;

template <typename T, long Num, long Den>
struct Period {
  T count;
};

Period<int, -1, 1000> period{-9};
unsigned long long largest_count = ~0ULL;
long long smallest_count = -9223372036854775807LL - 1;
float fractional_count = -1.5f;
long double precise_count = -1.25L;

int main() {}
