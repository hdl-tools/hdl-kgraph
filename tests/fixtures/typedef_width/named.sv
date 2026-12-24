// #514: a_q is declared by a type name alone and crosses ca -> cb through two flops.
module imported(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  import types::*;
  byte_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module local_type(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  typedef logic [7:0] b_t;
  b_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module packed_struct(input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] o);
  import types::*;
  pair_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module enum_type(input logic ca, input logic cb, input logic [2:0] d, output logic [2:0] o);
  import types::*;
  state_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module initialized(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  import types::*;
  byte_t a_q = 0, s1 = 0, s2 = 0;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module source_only(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  import types::*;
  byte_t a_q;
  logic [7:0] s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
