-- The entity that the configuration binds (#480), and another one.
library ieee; use ieee.std_logic_1164.all;
entity leaf_e is port (ca, cb, d : in std_logic; q : out std_logic); end;
architecture rtl of leaf_e is
  signal a_q, s1 : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then s1 <= a_q; q <= s1; end if; end process;
  gb : if true generate
    signal g_q, h1, h2 : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then g_q <= d; end if; end process;
    process (cb) begin if rising_edge(cb) then h1 <= g_q; h2 <= h1; end if; end process;
  end generate;
end;
library ieee; use ieee.std_logic_1164.all;
entity leaf_f is port (ca, cb, d : in std_logic; q : out std_logic); end;
architecture rtl of leaf_f is
  signal b_q, s1 : std_logic;
begin
  process (ca) begin if rising_edge(ca) then b_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then s1 <= b_q; q <= s1; end if; end process;
end;
