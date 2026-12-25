// Two flops per bit, written in place in a generate loop (#749).
module in_place (input logic ca, cb, input logic [3:0] d, output logic [3:0] o);
  logic [3:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[g]; end
  end
endmodule

module loop_net (input logic ca, cb, input logic [3:0] d, output logic [3:0] o);
  logic [3:0] w;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    logic m;
    wire n = w[g];
    always_ff @(posedge cb) begin m <= n; o[g] <= m; end
  end
endmodule

// The index is a run-time one: a mux in front of the first flop.
module run_time (input logic ca, cb, input logic [1:0] s, input logic [3:0] d,
                 output logic [3:0] o);
  logic [3:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) begin m[g] <= w[s]; o[g] <= m[g]; end
  end
endmodule

// A block in the loop has a net of the name of the genvar.
module hidden (input logic ca, cb, input logic [1:0] s, input logic [3:0] d,
               output logic [3:0] o);
  logic [3:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    if (1) begin : x
      logic [1:0] g;
      assign g = s;
      always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[g]; end
    end
  end
endmodule

// One first flop feeds a second one in each iteration.
module fan_out (input logic ca, cb, d, output logic [3:0] o);
  logic w, m;
  always_ff @(posedge ca) w <= d;
  always_ff @(posedge cb) m <= w;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) o[g] <= m;
  end
endmodule

// One flop per bit that can hold its value.
module one_flop (input logic ca, cb, en, input logic [3:0] d, output logic [3:0] o);
  logic [3:0] w;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) if (en) o[g] <= w[g]; else o[g] <= o[g];
  end
endmodule

// Another bit in each iteration, whatever the order (#773).
module mirrored #(parameter N = 4) (input logic ca, cb, input logic [N-1:0] d,
                                    output logic [N-1:0] o);
  logic [N-1:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < N; g++) begin : l
    always_ff @(posedge cb) begin m[g] <= w[N-1-g]; o[g] <= m[g]; end
  end
endmodule

// Two iterations take the same bit.
module halved (input logic ca, cb, input logic [3:0] d, output logic [3:0] o);
  logic [3:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) begin m[g] <= w[g/2]; o[g] <= m[g]; end
  end
endmodule
