// #514: a type name says nothing about its width, so a one-bit type counts as
// wide: a false alarm on the safe side, however the name is written.
module one_bit(input logic ca, input logic cb, input logic d, output logic o);
  import types::*;
  bit_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module one_bit_scoped(input logic ca, input logic cb, input logic d, output logic o);
  types::bit_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
