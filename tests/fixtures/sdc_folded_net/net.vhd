-- #417: the VHDL twin of net.sv; the extended net \B_q\ is case-sensitive.
library ieee; use ieee.std_logic_1164.all;
entity leaf is
  port (ca, cb, d : in std_logic; q, r : out std_logic);
end entity;
architecture rtl of leaf is
  signal a_q : std_logic;
  signal \B_q\ : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then \B_q\ <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
  process (cb) begin if rising_edge(cb) then r <= \B_q\; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid is
  port (ca, cb : in std_logic; d : in std_logic_vector(1 downto 0);
        q, r : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of mid is
begin
  u : entity work.leaf port map (ca => ca, cb => cb, d => d(0), q => q(0), r => r(0));
  v : entity work.leaf port map (ca => ca, cb => cb, d => d(1), q => q(1), r => r(1));
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is
  port (ca, cb : in std_logic; d : in std_logic_vector(1 downto 0);
        q, r : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of top is
begin
  m : entity work.mid port map (ca => ca, cb => cb, d => d, q => q, r => r);
end architecture;
