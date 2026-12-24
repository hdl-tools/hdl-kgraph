// #514: declarations whose type was recorded before.
module scoped(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  types::byte_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module var_keyword(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  import types::*;
  var byte_t a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module with_range(input logic ca, input logic cb, input logic [15:0] d, output logic [15:0] o);
  import types::*;
  byte_t [1:0] a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module inline_struct(input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] o);
  struct packed { logic valid; logic [2:0] tag; } a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module inline_enum(input logic ca, input logic cb, input logic [2:0] d, output logic [2:0] o);
  enum logic [2:0] { IDLE, RUN, STOP } a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module integer_type(input logic ca, input logic cb, input int d, output int o);
  int a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module packed_range(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  logic [7:0] a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module scalar(input logic ca, input logic cb, input logic d, output logic o);
  logic a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module net(input logic ca, input logic cb, input logic d, output logic o);
  reg a_q, s1;
  reg s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  assign o = s2;
endmodule
module sync(input logic clk, input types::byte_t d, output types::byte_t q);
  types::byte_t s;
  always_ff @(posedge clk) begin s <= d; q <= s; end
endmodule
module sync_top(input logic ca, input logic cb, input logic [7:0] d, output logic [7:0] o);
  logic [7:0] a_q;
  always_ff @(posedge ca) a_q <= d;
  sync u_sync(.clk(cb), .d(a_q), .q(o));
endmodule
