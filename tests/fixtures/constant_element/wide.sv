// #548: more than one bit of a_q crosses ca -> cb, or the graph cannot tell.
module slice(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] a_q;
  logic [1:0] s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[2:1]; o <= s; end
endmodule
module two_elements(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] a_q;
  logic s, t;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; t <= a_q[2]; o[1] <= t; end
endmodule
module two_processes(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] a_q;
  logic s, t;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
  always_ff @(posedge cb) begin t <= a_q[2]; o[1] <= t; end
endmodule
module whole_elsewhere(input logic ca, input logic cb, input logic [7:0] d, output logic o,
                       output logic [7:0] n);
  logic [7:0] a_q, m;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o <= s; end
  always_ff @(posedge cb) begin m <= a_q; n <= m; end
endmodule
module second_through_logic(input logic ca, input logic cb, input logic [7:0] d,
                            output logic [1:0] o);
  logic [7:0] a_q;
  logic s;
  wire x = a_q[2] & d[0];
  wire y = ~x;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
  always_ff @(posedge cb) o[1] <= y;
endmodule
module second_as_enable(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
  always_ff @(posedge cb) if (a_q[2]) o[1] <= d[0];
endmodule
module second_by_variable(input logic ca, input logic cb, input logic [2:0] i, input logic [7:0] d,
                          output logic [1:0] o);
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
  always_ff @(posedge cb) o[1] <= a_q[i];
endmodule
module second_of_a_skipped_branch(input logic ca, input logic cb, input logic [7:0] d,
                                  output logic [1:0] o);
  logic [7:0] a_q;
  logic s, t;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o[0] <= s; end
`ifdef ELEMENT_DEBUG
  always_ff @(posedge cb) begin t <= a_q[2]; o[1] <= t; end
`endif
endmodule
module vector_element(
  input logic ca, input logic cb, input logic [1:0] i, input logic [7:0] d, output logic [7:0] o);
  logic [7:0] a_q [0:3];
  logic [7:0] s;
  always_ff @(posedge ca) a_q[i] <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o <= s; end
endmodule
module packed_vector_element(
  input logic ca, input logic cb, input logic [1:0] i, input logic [7:0] d, output logic [7:0] o);
  logic [3:0][7:0] a_q;
  logic [7:0] s;
  always_ff @(posedge ca) a_q[i] <= d;
  always_ff @(posedge cb) begin s <= a_q[1]; o <= s; end
endmodule
module unknown_parameter(input logic ca, input logic cb, input logic [7:0] d, output logic o);
  localparam int K = $bits(d) - 1;
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[K]; o <= s; end
endmodule
module parameter_per_branch(input logic ca, input logic cb, input logic [7:0] d, output logic o);
`ifdef ELEMENT_DEBUG
  localparam int K = 1;
`else
  localparam int K = 2;
`endif
  logic [7:0] a_q;
  logic s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin s <= a_q[K]; o <= s; end
endmodule
module generate_parameter(input logic ca, input logic cb, input logic [7:0] d, output logic [3:0] o);
  logic [7:0] a_q;
  always_ff @(posedge ca) a_q <= d;
  for (genvar g = 0; g < 4; g++) begin : g_bit
    localparam int K = g;
    logic s, t;
    always_ff @(posedge cb) begin s <= a_q[K]; t <= s; end
  end
endmodule
