// #548: a_q is wide, but only one constant bit of it crosses ca -> cb, through
// two flops: a synchronizer, however the element is written.
package element_types;
  typedef logic [7:0] byte_t;
endpackage
module through_assign(input logic ca, input logic cb, input logic [7:0] d, output logic o);
  logic [7:0] a_q;
  logic w, s;
  always_ff @(posedge ca) a_q <= d;
  assign w = a_q[1];
  always_ff @(posedge cb) begin s <= w; o <= s; end
endmodule
module direct(input logic ca, input logic cb, input logic [7:0] d, output logic o);
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o <= s; end
endmodule
module by_localparam(input logic ca, input logic cb, input logic [7:0] d, output logic o);
  localparam int J = 1, K = J + 1;
  logic [7:0] a_q;
  logic s;
  wire w = a_q[K];
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= w; o <= s; end
endmodule
module by_parameter #(parameter int K = 3) (
  input logic ca, input logic cb, input logic [7:0] d, output logic o);
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[K]; o <= s; end
endmodule
module unpacked(input logic ca, input logic cb, input logic [1:0] i, input logic d, output logic o);
  logic a_q [4];
  logic w, s;
  always_ff @(posedge ca) a_q[i] <= d;
  assign w = a_q[1];
  always_ff @(posedge cb) begin s <= w; o <= s; end
endmodule
module bit_of_an_element(
  input logic ca, input logic cb, input logic [1:0] i, input logic [7:0] d, output logic o);
  logic [7:0] a_q [0:3];
  logic w, s;
  always_ff @(posedge ca) a_q[i] <= d;
  assign w = a_q[1][2];
  always_ff @(posedge cb) begin s <= w; o <= s; end
endmodule
module typed(input logic ca, input logic cb, input logic [7:0] d, output logic o);
  import element_types::*;
  byte_t a_q;
  logic w, s;
  always_ff @(posedge ca) a_q <= d;
  assign w = a_q[1];
  always_ff @(posedge cb) begin s <= w; o <= s; end
endmodule
// The other elements stay in ca, or go to another clock.
module others_elsewhere(input logic ca, input logic cb, input logic cc, input logic [7:0] d,
                        output logic o, output logic [7:0] n);
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) begin a_q <= d; n <= {a_q[6:0], a_q[7]}; end
  always_ff @(posedge cb) begin s <= a_q[1]; o <= s; end
  logic t, u;
  always_ff @(posedge cc) begin t <= a_q[2]; u <= t; end
endmodule
// Two synchronizers of the same bit.
module same_element_twice(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] a_q;
  logic s, t;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
  always_ff @(posedge cb) begin t <= a_q[1]; o[1] <= t; end
endmodule
