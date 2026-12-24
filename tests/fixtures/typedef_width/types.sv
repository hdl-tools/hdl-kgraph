// #514: the types named.sv, same.sv and one_bit.sv import.
package types;
  typedef logic [7:0] byte_t;
  typedef struct packed { logic valid; logic [2:0] tag; } pair_t;
  typedef enum logic [2:0] { IDLE, RUN, STOP } state_t;
  typedef logic bit_t;
endpackage
